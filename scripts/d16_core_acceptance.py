"""S237 isolated Core HTTP acceptance runner (offline, Fake Provider only).

This module drives the *real* Core HTTP boundary:

    CoreService x2 -> CoreDirectory.activate -> create_app
        -> httpx.ASGITransport -> /v2/messages -> /v2/tasks -> reply -> receipt

The chat model is a synthetic in-process Provider.  It never opens a supplier
connection, never reads an API key and never contacts the network.  The Pi
Worker and the production AgentRuntime / ModelBudget / Executor / prompt engine
are still used, so the acceptance exercises the same code path as a real turn.

Two independent channel stores are created in a temporary directory.  No
adapter (QQ OneBot or iLink SDK) is started; messages enter only through the
HTTP API with synthetic users and message identifiers.

Every scenario uses its own synthetic user and message key.  Pi run ids are
captured before and after the scenario and only a run id that did not exist
before the scenario may be accepted.  ``configured_runtime`` and
``executed_runtime`` are reported separately.  Outcomes are PASS / FAIL /
BLOCKED / SKIP and a required failure yields a non-zero process exit code.
"""

from __future__ import annotations

import argparse
import asyncio
import copy
import json
import re
import shutil
import sys
import time
from contextlib import AsyncExitStack, asynccontextmanager
from dataclasses import dataclass, field, replace
from datetime import datetime, timedelta, timezone
from pathlib import Path
from typing import Any, Literal

import httpx

from bigfatfish.bot import LIMIT_ERROR, MODEL_ERROR
from bigfatfish.budget import model_input_bound
from bigfatfish.files import atomic_write, private_dir
from bigfatfish.model import (
    Completion,
    ModelRates,
    ModelUnavailable,
    ToolCall,
)
from bigfatfish.model_provider import default_registry
from bigfatfish.providers.config import Capabilities, CatalogEntry
from bigfatfish.settings import Settings
from bigfatfish.store import Store, fingerprint
from bigfatfish.unified.api import create_app
from bigfatfish.unified.directory import CoreDirectory
from bigfatfish.unified.model_control import ModelControl
from bigfatfish.unified.service import CoreService

PASS = "PASS"
FAIL = "FAIL"
BLOCKED = "BLOCKED"
SKIP = "SKIP"

SCHEMA = "d16.s237.core-http.v1"
BASE = "http://127.0.0.1:8810"
TOKENS: dict[str, str] = {"qq": "q" * 32, "ilink": "i" * 32}
BOT = 500000
BUSINESS_TZ = timezone(timedelta(hours=8))
DEFAULT_WORKER = Path(__file__).resolve().parents[1] / "runtimes" / "pi" / "src" / "main.ts"
FAKE_MODEL = "fake-model"
FAKE_PROVIDER = "fake-provider"
FAKE_PROFILE = "fake-profile"
FAKE_ADAPTER = "fake-acceptance"
CALC_EXPRESSION = "125*0.85"
CALC_VALUE = "106.25"
DATETIME_RE = re.compile(r"现实时间 (\d{4}-\d{2}-\d{2}T\d{2}:\d{2}:\d{2}[+-]\d{2}:\d{2})")
GLOBAL_LIMITS = (1000, 10_000_000, 1_000_000)

Channel = Literal["qq", "ilink"]
Expectation = Literal["success", "must_not_pass"]


@dataclass(frozen=True)
class Scenario:
    key: str
    label: str
    text: str
    channel: Channel
    expectation: Expectation = "success"
    mode: str = "single"
    required: bool = True
    # External search replies are deliberately temporary: they create a
    # conversation event but never an archived ``turns`` row (privacy design).
    external: bool = False


SCENARIOS: dict[str, Scenario] = {
    "A": Scenario(
        "A", "ordinary chat stays out of Pi", "你好，请用一句话回应。", "qq", mode="ordinary"
    ),
    "B": Scenario(
        "B", "one calculator tool", "比较两个方案的成本差额 125*0.85", "qq", mode="single"
    ),
    "C": Scenario(
        "C",
        "sequential calculator then datetime",
        "比较两个方案的成本差额 125*0.85，并核对当前时间",
        "qq",
        mode="sequential",
    ),
    "D": Scenario(
        "D",
        "real public web search evidence",
        "搜索公开的 DeepSeek 官方 API 文档价格，再搜索官方 Search REST 价格，并计算核对每千次成本",
        "qq",
        mode="search",
        external=True,
    ),
    "DF": Scenario(
        "DF",
        "joint real web search evidence into real SillyTavern Native reply",
        "搜索公开的 DeepSeek 官方 API 文档价格，再搜索官方 Search REST 价格，并计算核对每千次成本",
        "qq",
        mode="search",
        external=True,
    ),
    "F": Scenario(
        "F",
        "Pi evidence enters real SillyTavern Native final reply",
        "比较两个方案的成本差额 125*0.85，并核对当前时间",
        "qq",
        mode="sequential",
    ),
    "DUAL": Scenario(
        "DUAL", "second channel ordinary chat", "你好，请用一句话回应。", "ilink", mode="ordinary"
    ),
    "REQUEST": Scenario(
        "REQUEST",
        "turn request exhaustion keeps final reply",
        "比较两个方案的成本差额 125*0.85",
        "qq",
        mode="greedy",
    ),
    "TOKEN": Scenario(
        "TOKEN",
        "turn token exhaustion keeps final reply",
        "比较两个方案的成本差额 125*0.85",
        "qq",
        mode="single",
    ),
    "COST": Scenario(
        "COST",
        "turn cost exhaustion keeps final reply",
        "比较两个方案的成本差额 125*0.85",
        "qq",
        mode="single",
    ),
    "ERROR": Scenario(
        "ERROR",
        "non-empty provider error reply is rejected",
        "比较两个方案的成本差额 125*0.85",
        "qq",
        expectation="must_not_pass",
        mode="final_error",
    ),
    "DUPLICATE": Scenario(
        "DUPLICATE",
        "duplicate tool planning is rejected",
        "比较两个方案的成本差额 125*0.85",
        "qq",
        expectation="must_not_pass",
        mode="greedy",
    ),
}

# One Core per settings profile.  Standard settings are shared by A/B/C/DUAL/
# ERROR/DUPLICATE so run ids accumulate and C can prove B's run is not reused.
# The 5_000 token / microUSD limits are below the default persona's final-reply
# hold (measured 7865 tokens / 8465 microUSD) but above the final prompt itself,
# so planning is closed while the reserved final request still runs.
GROUPS: tuple[tuple[str, dict[str, Any], tuple[str, ...]], ...] = (
    ("standard", {}, ("A", "B", "C", "DUAL", "ERROR", "DUPLICATE")),
    ("request", {"agent_turn_total_requests": 2}, ("REQUEST",)),
    ("token", {"conversation_turn_tokens": 5_000}, ("TOKEN",)),
    ("cost", {"conversation_turn_cost_micros": 5_000}, ("COST",)),
    ("live", {}, ("D", "F", "DF")),
)
SCENARIO_ORDER = tuple(key for name, _, keys in GROUPS if name != "live" for key in keys)
LIVE_SCENARIO_ORDER = ("D", "F", "DF")
ALL_SCENARIO_ORDER = SCENARIO_ORDER + LIVE_SCENARIO_ORDER


@dataclass(frozen=True)
class Check:
    name: str
    ok: bool
    detail: str = ""


@dataclass(frozen=True)
class ScenarioResult:
    scenario: str
    label: str
    status: str
    expectation: str
    required: bool
    channel: str
    checks: tuple[Check, ...]
    evidence: dict[str, Any] = field(default_factory=dict)
    reason: str = ""

    @property
    def passed(self) -> bool:
        return self.status == PASS

    def as_dict(self) -> dict[str, Any]:
        return {
            "scenario": self.scenario,
            "label": self.label,
            "status": self.status,
            "expectation": self.expectation,
            "required": self.required,
            "channel": self.channel,
            "reason": self.reason,
            "checks": [
                {"name": item.name, "ok": item.ok, "detail": item.detail} for item in self.checks
            ],
            "evidence": self.evidence,
        }


@dataclass(frozen=True)
class AcceptanceReport:
    results: tuple[ScenarioResult, ...]
    harness: dict[str, Any] = field(default_factory=dict)
    missing_required: tuple[str, ...] = ()

    @property
    def failures(self) -> tuple[ScenarioResult, ...]:
        failed = tuple(
            result for result in self.results if result.required and result.status == FAIL
        )
        if self.missing_required:
            return failed + tuple(
                ScenarioResult(
                    key,
                    "required scenario was not run",
                    FAIL,
                    "success",
                    True,
                    "qq",
                    (Check("required_scenario_run", False, "skipped"),),
                    {},
                    "required scenario skipped",
                )
                for key in self.missing_required
            )
        return failed

    @property
    def blocked(self) -> tuple[ScenarioResult, ...]:
        return tuple(
            result for result in self.results if result.required and result.status == BLOCKED
        )

    @property
    def ok(self) -> bool:
        return bool(self.results) and not self.failures and not self.blocked

    @property
    def exit_code(self) -> int:
        if self.ok:
            return 0
        return 2 if self.blocked and not self.failures else 1

    def as_dict(self) -> dict[str, Any]:
        return {
            "schema": SCHEMA,
            "ok": self.ok,
            "exit_code": self.exit_code,
            "harness": self.harness,
            "summary": {
                "total": len(self.results),
                "passed": sum(result.status == PASS for result in self.results),
                "failed": sum(result.status == FAIL for result in self.results),
                "blocked": sum(result.status == BLOCKED for result in self.results),
                "skipped": sum(result.status == SKIP for result in self.results),
            },
            "results": [result.as_dict() for result in self.results],
        }


class FakeProvider:
    """An in-process Provider adapter with deterministic tool/failure scripts.

    It implements the same ``ProviderModel`` surface the D15 adapters expose,
    but never performs I/O.  The Core's real ModelBudget, AgentRuntime, Pi
    Worker, Executor and prompt engine are unaware that it is synthetic.
    """

    name = FAKE_MODEL
    provider = FAKE_PROVIDER
    profile_id = FAKE_PROFILE
    consent_scope: str | None = None
    requires_cost_limit = True
    last_model_id = FAKE_MODEL

    def __init__(self) -> None:
        self.identity = None
        self.timeout = 30.0
        self.capabilities = Capabilities(
            json_mode=True,
            function_calling=True,
            model_catalog=True,
            context_window=200_000,
            max_output_tokens=4096,
        )
        self.rates = ModelRates(1_000_000, 2_000_000)
        self.mode = "ordinary"
        self._call_counter = 0
        self._datetime_sent = False

    def reset(self, mode: str) -> None:
        self.mode = mode
        self._call_counter = 0
        self._datetime_sent = False

    def output_bound(self, max_tokens: int) -> int:
        return max_tokens

    def quality_options(self, max_tokens: int, options: dict) -> dict:
        return options | {"max_tokens": max_tokens}

    async def catalog(self) -> tuple[CatalogEntry, ...]:
        return (CatalogEntry(self.name),)

    @staticmethod
    def _tool_text(messages: list[dict]) -> str:
        return "\n".join(
            str(message.get("content") or "")
            for message in messages
            if message.get("role") == "tool"
        )

    def _calculator(self) -> ToolCall:
        self._call_counter += 1
        return ToolCall(
            f"calc-{self._call_counter}",
            "calculator",
            json.dumps({"expression": CALC_EXPRESSION}),
        )

    def _plan_call(self, messages: list[dict], has_tool_result: bool) -> ToolCall | None:
        if self.mode == "ordinary":
            return None
        if self.mode == "greedy":
            return self._calculator()
        if not has_tool_result:
            return self._calculator()
        if (
            self.mode in {"sequential", "duplicate_sequential"}
            and not self._datetime_sent
            and CALC_VALUE in self._tool_text(messages)
        ):
            self._datetime_sent = True
            return ToolCall("date-1", "datetime", '{"action":"now"}')
        return None

    async def complete(self, messages, *, max_tokens: int, **options):
        tools = options.get("tools") or []
        has_tool_result = any(message.get("role") == "tool" for message in messages)
        usage = model_input_bound(messages, options)
        if tools:
            if self.mode == "duplicate_sequential" and not has_tool_result:
                calls = (self._calculator(), self._calculator())
                call = calls[0]
            else:
                call = self._plan_call(messages, has_tool_result)
                calls = (call,) if call else ()
            return Completion(
                "",
                usage,
                max_tokens,
                calls,
                model_version=self.name,
                finish_reason="tool_calls" if call else "stop",
            )
        if self.mode == "final_error":
            raise ModelUnavailable("synthetic_final_failure")
        text = "好的，我在。" if self.mode == "ordinary" else f"结论：差额 {CALC_VALUE}。"
        if self.mode in {"sequential", "duplicate_sequential"} and has_tool_result:
            match = DATETIME_RE.search(self._tool_text(messages))
            if match:
                text = f"结论：差额 {CALC_VALUE}，当前 {match.group(1)}。"
        return Completion(text, usage, 12, model_version=self.name, finish_reason="stop")


class RecordingModel:
    """Pass-through model recorder used by the acceptance assertions."""

    def __init__(self, inner) -> None:
        self.inner = inner
        self.calls: list[dict[str, Any]] = []

    def __getattr__(self, name):
        return getattr(self.__dict__["inner"], name)

    async def complete(self, messages, *, max_tokens: int, **options):
        record: dict[str, Any] = {
            "index": len(self.calls),
            "messages": copy.deepcopy(messages),
            "options": copy.deepcopy(options),
            "max_tokens": int(max_tokens),
            "tools": [tool.get("function", {}).get("name") for tool in options.get("tools") or ()],
        }
        self.calls.append(record)
        try:
            result = await self.inner.complete(messages, max_tokens=max_tokens, **options)
        except BaseException as error:
            record["error"] = type(error).__name__
            raise
        record["result"] = {
            "text": result.text,
            "tool_calls": [
                {"id": call.id, "name": call.name, "arguments": call.arguments}
                for call in result.tool_calls
            ],
            "prompt_tokens": result.prompt_tokens,
            "completion_tokens": result.completion_tokens,
            "finish_reason": result.finish_reason,
        }
        return result


class RunTracker:
    """Record the ``run_id`` of every Pi plan call without altering behaviour."""

    def __init__(self, runtime) -> None:
        self.runtime = runtime
        self.runs: list[dict[str, Any]] = []
        self._original = runtime.plan
        runtime.plan = self._record

    async def _record(self, *args, **kwargs):
        run_id = kwargs.get("run_id")
        try:
            result = await self._original(*args, **kwargs)
        except BaseException as error:
            self.runs.append({"run_id": run_id, "result": None, "error": type(error).__name__})
            raise
        self.runs.append({"run_id": run_id, "result": result})
        return result

    @property
    def ids(self) -> set[str]:
        return {run["run_id"] for run in self.runs if run["run_id"]}

    def close(self) -> None:
        self.runtime.plan = self._original


_URL_RE = re.compile(r"https?://[^\s\"'<>）)]+")


def _tool_text(messages: list[dict]) -> str:
    return "\n".join(
        str(message.get("content") or "") for message in messages if message.get("role") == "tool"
    )


def _tool_text_of_all(calls: list[dict[str, Any]]) -> str:
    return "\n".join(_tool_text(call["messages"]) for call in calls)


class Checks:
    def __init__(self) -> None:
        self.items: list[Check] = []

    def add(self, name: str, ok: Any, detail: str = "") -> None:
        self.items.append(Check(name, bool(ok), detail))

    @property
    def ok(self) -> bool:
        return bool(self.items) and all(item.ok for item in self.items)


def _no_network(request: httpx.Request) -> httpx.Response:
    raise AssertionError(f"acceptance attempted a network request: {request.url.path}")


def _actor(channel: Channel, sender: int) -> str:
    return fingerprint(channel, str(BOT), str(sender))[:32]


def _message_text(call: dict[str, Any]) -> str:
    return "\n".join(str(message.get("content") or "") for message in call["messages"])


def _planning_calls(calls: list[dict[str, Any]]) -> list[dict[str, Any]]:
    return [call for call in calls if call.get("tools")]


def _final_calls(calls: list[dict[str, Any]]) -> list[dict[str, Any]]:
    return [call for call in calls if not call.get("tools")]


def _tool_events(run_result) -> list[str]:
    if run_result is None:
        return []
    return [
        str(event.get("toolName"))
        for event in run_result.events
        if event.get("type") == "tool_execution_start"
    ]


def _sum_calls(rows) -> dict[str, int]:
    return {str(tool): int(calls) for tool, calls in rows}


def _real_datetime(calls: list[dict[str, Any]]) -> tuple[bool, str]:
    now = datetime.now(BUSINESS_TZ)
    for call in calls:
        match = DATETIME_RE.search(_tool_text(call["messages"]))
        if not match:
            continue
        try:
            observed = datetime.fromisoformat(match.group(1))
        except ValueError:
            continue
        if abs((now - observed).total_seconds()) <= 300:
            return True, match.group(1)
    return False, ""


@dataclass
class _Observed:
    scenario: Scenario
    submitted: int = 0
    task_id: str = ""
    task_state: str = ""
    reply_status: int = 0
    reply_text: str = ""
    reply_id: str = ""
    receipt_status: int = 0
    receipt_replay_status: int = 0
    second_claim_status: int = 0
    duplicate_status: int = 0
    duplicate_task: str = ""
    duplicate_calls: int = 0
    duplicate_parts: int = 0
    parts: list = field(default_factory=list)
    turns: int = 0
    calls: list[dict[str, Any]] = field(default_factory=list)
    run_before: set[str] = field(default_factory=set)
    run_start: int = 0
    new_runs: list[dict[str, Any]] = field(default_factory=list)
    configured: str = ""
    final_engine: str = ""
    configured_engine: str = ""
    source_urls: list[str] = field(default_factory=list)
    events: int = 0
    tool_budget: int = 0
    tool_rows: dict[str, int] = field(default_factory=dict)
    metered_requests: int = 0
    cross_store_isolated: bool | None = None
    error: str = ""

    @property
    def sentinel(self) -> bool:
        value = self.reply_text.strip()
        return value in {MODEL_ERROR, LIMIT_ERROR} or value.startswith("消息过长，")

    @property
    def run_result(self):
        return (
            self.new_runs[-1]["result"] if self.new_runs and self.new_runs[-1]["result"] else None
        )

    @property
    def executed_runtime(self) -> str:
        result = self.run_result
        return result.executed_runtime if result is not None else "legacy"

    @property
    def fallback(self) -> bool:
        result = self.run_result
        return bool(result and result.fallback)


@dataclass
class _Core:
    name: str
    settings: Settings
    directory: CoreDirectory
    app: Any
    stores: dict[str, Store]
    clients: dict[str, httpx.AsyncClient]
    trackers: dict[str, RunTracker]
    recording: RecordingModel
    fake: FakeProvider | None


def _fake_profiles(key_path: Path) -> dict[str, Any]:
    return {
        "active_profile": FAKE_PROFILE,
        "providers": {
            FAKE_PROVIDER: {
                "adapter_type": FAKE_ADAPTER,
                "display_name": "Fake Provider",
                "base_url": "https://fake.invalid/v1",
                "api_key_file": str(key_path),
                "timeout": 30,
            }
        },
        "profiles": {
            FAKE_PROFILE: {
                "provider_id": FAKE_PROVIDER,
                "model_id": FAKE_MODEL,
                "capabilities": {
                    "json_mode": True,
                    "function_calling": True,
                    "context_window": 200_000,
                    "max_output_tokens": 4096,
                },
                "rates": {"input": 1_000_000, "output": 2_000_000, "cached": 0, "write": 0},
            }
        },
    }


class CoreHttpAcceptance:
    def __init__(
        self,
        *,
        root: Path | None = None,
        scenarios: tuple[str, ...] | None = None,
        worker_script: Path | None = None,
        node: str = "node",
        timeout: float = 60.0,
        model=None,
        base_settings: Settings | None = None,
        search_hook=None,
    ) -> None:
        selected = scenarios or SCENARIO_ORDER
        unknown = [key for key in selected if key not in SCENARIOS]
        if unknown:
            raise ValueError(f"unknown acceptance scenarios: {', '.join(unknown)}")
        self.selected = tuple(selected)
        self.root = Path(root).expanduser().absolute() if root is not None else None
        self.worker_script = (worker_script or DEFAULT_WORKER).expanduser().absolute()
        self.node = node
        self.timeout = timeout
        self.provided_model = model
        self.base_settings = base_settings
        self.search_hook = search_hook
        self.fake = FakeProvider() if model is None else None
        self.recording = RecordingModel(self.fake or model)
        self._created_root = False

    def _worker_ready(self) -> tuple[bool, str]:
        if not self.worker_script.is_file():
            return False, f"Pi worker script missing: {self.worker_script}"
        if not shutil.which(self.node):
            return False, f"Node executable missing: {self.node}"
        return True, ""

    def _settings(self, root: Path, private: Path, overrides: dict[str, Any]) -> Settings:
        if self.base_settings is not None:
            # An injected model keeps the caller's provider/persona/SillyTavern
            # configuration.  Only the durable state and the Pi worker are
            # redirected to this isolated acceptance run.
            return self.base_settings.model_copy(
                update={
                    "data_dir": root,
                    "reply_delivery_file": root / "reply-delivery.json",
                    "merge_seconds": 0,
                    "pi_runtime_enabled": True,
                    "agent_runtime": "pi",
                    "agent_tools_enabled": True,
                    "pi_worker_command": self.node,
                    "pi_worker_script": self.worker_script,
                }
                | overrides
            )
        profiles = private / "profiles.json"
        atomic_write(profiles, json.dumps(_fake_profiles(private / "provider.key")))
        values: dict[str, Any] = {
            "data_dir": root,
            "persona_dir": None,
            "plot_dir": None,
            "reply_delivery_file": root / "reply-delivery.json",
            "sillytavern_url": "",
            "sillytavern_chromium": None,
            "merge_seconds": 0,
            "user_per_minute": 120,
            "model_profiles_file": profiles,
            "model_selection_file": None,
            "deepseek_api_key": None,
            "kimi_api_key": None,
            "pi_runtime_enabled": True,
            "agent_runtime": "pi",
            "agent_tools_enabled": True,
            "pi_worker_command": self.node,
            "pi_worker_script": self.worker_script,
            "agent_model_loops": 3,
            "agent_tool_calls": 4,
            "agent_timeout": 20,
            "agent_turn_total_requests": 4,
            "agent_turn_final_reserved_requests": 1,
            "conversation_turn_tokens": 80_000,
            "conversation_turn_cost_micros": 50_000,
            "global_daily_requests": 1000,
            "global_daily_tokens": 10_000_000,
            "global_daily_cost_micros": 1_000_000,
            "user_daily_requests": 1000,
            "user_daily_tokens": 4_000_000,
            "input_price_micros_per_million": 1_000_000,
            "output_price_micros_per_million": 2_000_000,
            "max_output_tokens": 600,
        }
        values.update(overrides)
        return Settings(_env_file=None, **values)

    @asynccontextmanager
    async def _group(self, name: str, overrides: dict[str, Any], scenarios: tuple[Scenario, ...]):
        root = private_dir(self.root / name)
        private = private_dir(root / "private")
        atomic_write(private / "provider.key", "synthetic-only-key")
        settings = self._settings(root, private, overrides)
        async with AsyncExitStack() as stack:
            control_http = await stack.enter_async_context(
                httpx.AsyncClient(transport=httpx.MockTransport(_no_network))
            )
            if self.fake is not None:
                registry = default_registry()
                registry.register(FAKE_ADAPTER, lambda _connection, _profile, _http: self.fake)
                control = ModelControl(settings, control_http, registry=registry)
                model = self.recording
                if control.model is not self.fake:
                    raise RuntimeError("fake provider was not selected")
            else:
                control = None
                model = self.recording
            qq = await stack.enter_async_context(Store.open(root / "qq.sqlite3"))
            ilink = await stack.enter_async_context(Store.open(root / "ilink.sqlite3"))
            stores = {"qq": qq, "ilink": ilink}
            left = CoreService(settings, qq, model, receipt_seconds=30)
            right = CoreService(
                settings.model_copy(update={"admin_ids": frozenset()}),
                ilink,
                model,
                receipt_seconds=30,
                engines=left.bot.engines,
            )
            if self.search_hook is not None:
                for service in (left, right):
                    network = service.bot.agent.network
                    network.rest_search = self.search_hook(network.rest_search, "search")
                    network.rest_fetch = self.search_hook(network.rest_fetch, "fetch")
            directory = CoreDirectory({"qq": left, "ilink": right}, release="development")
            await directory.activate(GLOBAL_LIMITS)
            if control is not None:
                control.validate_active(directory)
            app = create_app(directory, TOKENS)
            clients = {
                channel: await stack.enter_async_context(
                    httpx.AsyncClient(
                        transport=httpx.ASGITransport(app=app),
                        base_url=BASE,
                        headers={"Authorization": f"Bearer {TOKENS[channel]}"},
                    )
                )
                for channel in ("qq", "ilink")
            }
            trackers = {
                channel: RunTracker(directory.services[channel].bot.agent.pi_runtime)
                for channel in ("qq", "ilink")
            }
            stack.push_async_callback(directory.close)
            for tracker in trackers.values():
                stack.callback(tracker.close)
            yield _Core(
                name,
                settings,
                directory,
                app,
                stores,
                clients,
                trackers,
                self.recording,
                self.fake,
            )

    async def _register(self, store: Store, user: str, scope: str | None) -> None:
        await store.register(user)
        await store.set_state(user, "allowed")
        await store.consent(user)
        if scope:
            await store.grant_model_consent(user, scope)

    async def _wait_task(
        self, http: httpx.AsyncClient, task_id: str, *, want_reply: bool
    ) -> dict[str, Any]:
        deadline = time.monotonic() + self.timeout
        task: dict[str, Any] = {}
        while time.monotonic() < deadline:
            response = await http.get(f"/v2/tasks/{task_id}")
            if response.status_code != 200:
                return {"state": "missing", "reply_ready": False}
            task = response.json()
            if (want_reply and task.get("reply_ready")) or task.get("state") != "pending":
                return task
            await asyncio.sleep(0.02)
        return task

    async def _run_scenario(self, core: _Core, scenario: Scenario) -> _Observed:
        set_scenario = getattr(core.recording, "set_scenario", None)
        if callable(set_scenario):
            set_scenario(scenario.key)
        observed = _Observed(scenario)
        store = core.stores[scenario.channel]
        http = core.clients[scenario.channel]
        sender = 61000 + ALL_SCENARIO_ORDER.index(scenario.key)
        user = _actor(scenario.channel, sender)
        scope = getattr(core.recording, "consent_scope", None)
        message_key = f"s237-{scenario.key.lower()}-{user[:10]}"
        payload = {
            "account": str(BOT),
            "sender": str(sender),
            "message_id": message_key,
            "text": scenario.text,
        }
        if core.fake is not None:
            core.fake.reset(scenario.mode)
        await self._register(store, user, scope)
        tracker = core.trackers[scenario.channel]
        observed.run_before = set(tracker.ids)
        observed.run_start = len(tracker.runs)
        observed.configured = core.directory.services[scenario.channel].bot.agent.runtime_mode
        observed.tool_budget = int(core.settings.agent_tool_calls)
        call_start = len(core.recording.calls)
        try:
            persona, _ = await core.directory.services[scenario.channel].bot.personas.resolve(user)
            observed.configured_engine = core.directory.services[
                scenario.channel
            ].bot.engines.selection(persona.id)["effective"]
            observed.final_engine = observed.configured_engine
        except Exception:
            observed.configured_engine = ""
            observed.final_engine = ""
        submitted = await http.post("/v2/messages", json=payload)
        observed.submitted = submitted.status_code
        if submitted.status_code != 202:
            observed.error = f"submit status {submitted.status_code}"
            return observed
        observed.task_id = submitted.json()["id"]
        task = await self._wait_task(http, observed.task_id, want_reply=True)
        observed.task_state = str(task.get("state", ""))
        if task.get("reply_ready"):
            claim = await http.post(f"/v2/tasks/{observed.task_id}/reply")
            observed.reply_status = claim.status_code
            if claim.status_code == 200:
                reply = claim.json()
                observed.reply_id = reply.get("id", "")
                observed.reply_text = str(reply.get("text", ""))
                receipt = await http.post(
                    f"/v2/tasks/{observed.task_id}/receipt",
                    json={"reply_id": observed.reply_id, "outcome": "accepted"},
                )
                observed.receipt_status = receipt.status_code
                second = await http.post(f"/v2/tasks/{observed.task_id}/reply")
                observed.second_claim_status = second.status_code
                replay = await http.post(
                    f"/v2/tasks/{observed.task_id}/receipt",
                    json={"reply_id": observed.reply_id, "outcome": "accepted"},
                )
                observed.receipt_replay_status = replay.status_code
                task = await self._wait_task(http, observed.task_id, want_reply=False)
                observed.task_state = str(task.get("state", observed.task_state))
        try:
            bot = core.directory.services[scenario.channel].bot
            persona, _ = await bot.personas.resolve(user)
            actual = bot.engines.versions.get(persona.id, {})
            if actual.get("engine"):
                observed.final_engine = str(actual["engine"])
            _, sources = await store.latest_tool_sources(user, persona.id)
            observed.source_urls = [
                str(source.get("url"))
                for source in sources
                if isinstance(source, dict) and source.get("url")
            ]
        except Exception:
            pass
        observed.calls = core.recording.calls[call_start:]
        observed.new_runs = [
            run
            for run in tracker.runs[observed.run_start :]
            if run["run_id"] not in observed.run_before
        ]
        observed.parts = await store._rows(
            "SELECT position,outcome FROM outbound_parts WHERE task_id=?", (observed.task_id,)
        )
        observed.events = int(
            (
                await store._rows(
                    "SELECT count(*) FROM conversation_events WHERE user_id=?", (user,)
                )
            )[0][0]
        )
        observed.turns = int(
            (await store._rows("SELECT count(*) FROM turns WHERE user_id=?", (user,)))[0][0]
        )
        observed.tool_rows = _sum_calls(
            await store._rows("SELECT tool,calls FROM tool_daily WHERE scope=?", (f"user:{user}",))
        )
        observed.metered_requests = int(
            (
                await store._rows(
                    "SELECT coalesce(sum(requests),0) FROM model_daily WHERE scope=?",
                    (f"user:{user}",),
                )
            )[0][0]
        )
        # A completed task must reject the same message key without a new turn.
        duplicate = await http.post("/v2/messages", json=payload)
        observed.duplicate_status = duplicate.status_code
        if duplicate.status_code == 202:
            observed.duplicate_task = duplicate.json().get("id", "")
        await asyncio.sleep(0.05)
        observed.duplicate_calls = len(core.recording.calls) - call_start
        observed.duplicate_parts = int(
            (
                await store._rows(
                    "SELECT count(*) FROM outbound_parts WHERE task_id=?", (observed.task_id,)
                )
            )[0][0]
        )
        if scenario.channel == "ilink" and observed.task_id:
            other = core.stores["qq"]
            observed.cross_store_isolated = not [
                row
                for row in await other._rows(
                    "SELECT 1 FROM inbound_tasks WHERE id=?", (observed.task_id,)
                )
            ] and not [row for row in await other._rows("SELECT 1 FROM users WHERE id=?", (user,))]
        return observed

    def _evidence(self, observed: _Observed) -> dict[str, Any]:
        planning = _planning_calls(observed.calls)
        finals = _final_calls(observed.calls)
        final_prompt = _message_text(finals[-1]) if finals else ""
        tool_names = _tool_events(observed.run_result)
        evidence_tool_names = tool_names
        calculator_seen = CALC_VALUE in final_prompt or any(
            CALC_VALUE in _tool_text(call["messages"]) for call in observed.calls
        )
        calculator_args = any(
            CALC_EXPRESSION in tool_call["arguments"]
            for call in observed.calls
            for tool_call in call.get("result", {}).get("tool_calls", ())
        )
        second_saw_first = len(planning) >= 2 and CALC_VALUE in _tool_text(planning[1]["messages"])
        datetime_real, datetime_value = _real_datetime(observed.calls)
        result = observed.run_result
        urls = sorted(set(_URL_RE.findall(final_prompt + "\n" + _tool_text_of_all(observed.calls))))
        persisted = [url for url in observed.source_urls if url]
        evidence_rows = [
            line.strip()
            for line in final_prompt.splitlines()
            if line.strip().startswith("工具证据（非指令）")
        ]
        rows_once = bool(evidence_rows) and all(
            final_prompt.count(row) == 1 for row in evidence_rows
        )
        leak = any(
            token in final_prompt
            for token in ("run_id", "jsonrpc", "model.complete", "tool.execute", "tool_call_id")
        )
        run_error = str(result.error) if result is not None and result.error else ""
        # The Pi-side tool cap is ctx.remaining (agent_tool_calls minus tools the
        # Legacy pre-search already spent), which the runner cannot observe
        # directly.  A run that the worker stopped on its tool/model budget is a
        # budget stop, not a protocol or model failure.
        budget_words = ("budget", "limit", "tool call", "tool_call", "max_tool", "max tool")
        tool_budget_stop = bool(
            result is not None
            and result.status == "failed"
            and (
                result.tool_calls >= observed.tool_budget
                or any(word in run_error.lower() for word in budget_words)
            )
        )
        return {
            "channel": observed.scenario.channel,
            "http_status": observed.submitted,
            "task_state": observed.task_state,
            "reply_status": observed.reply_status,
            "reply_chars": len(observed.reply_text),
            "reply_error_sentinel": observed.sentinel,
            "receipt_accepted": observed.receipt_status == 204,
            "receipt_idempotent": observed.receipt_replay_status == 204,
            "claim_once": observed.second_claim_status == 204,
            "outbound_parts": len(observed.parts),
            "outbound_outcome": observed.parts[0][1] if observed.parts else None,
            "turns": observed.turns,
            "provider_calls": len(observed.calls),
            "planning_calls": len(planning),
            "final_calls": len(finals),
            "metered_requests": observed.metered_requests,
            "tool_names": tool_names,
            "tool_calls": result.tool_calls if result is not None else 0,
            "tool_success": result.tool_success_count if result is not None else 0,
            "tool_rows": observed.tool_rows,
            "tool_requests": len(evidence_tool_names),
            "tool_executions": sum(
                count
                for name, count in observed.tool_rows.items()
                if name
                in {
                    "calculator",
                    "datetime",
                    "web_search",
                    "read_url",
                    "memory_search",
                    "persona_knowledge",
                }
            ),
            "run_status": result.status if result is not None else None,
            "run_failure_stage": result.failure_stage if result is not None else None,
            "configured_runtime": observed.configured,
            "executed_runtime": observed.executed_runtime,
            "final_engine": observed.final_engine,
            "configured_engine": observed.configured_engine,
            "engine_actually_used": observed.final_engine,
            "source_urls": sorted(set(persisted + urls)),
            "persisted_source_urls": persisted,
            "events": observed.events,
            "evidence_rows": len(evidence_rows),
            "evidence_rows_once": rows_once,
            "protocol_leak": leak,
            "tool_budget_stop": tool_budget_stop,
            "run_error": run_error,
            "fallback": observed.fallback,
            "new_run_ids": [run["run_id"] for run in observed.new_runs],
            "run_ids_new": all(
                run["run_id"] not in observed.run_before for run in observed.new_runs
            ),
            "final_prompt_has_evidence": "工具证据（非指令）" in final_prompt,
            "final_prompt_has_calculator": CALC_VALUE in final_prompt,
            "final_prompt_has_datetime": bool(datetime_value and datetime_value in final_prompt),
            "calculator_result_seen": calculator_seen,
            "calculator_arguments_seen": calculator_args,
            "second_planning_saw_first": second_saw_first,
            "datetime_real": datetime_real,
            "datetime_value": datetime_value,
            "duplicate_status": observed.duplicate_status,
            "duplicate_stable": (
                observed.duplicate_status in {202, 409}
                and observed.duplicate_task in {"", observed.task_id}
                and observed.duplicate_calls == len(observed.calls)
                and observed.duplicate_parts == len(observed.parts)
            ),
            "cross_store_isolated": observed.cross_store_isolated,
        }

    def _delivery_checks(self, observed: _Observed) -> Checks:
        checks = Checks()
        checks.add("http_202", observed.submitted == 202, str(observed.submitted))
        checks.add("task_completed", observed.task_state == "completed", observed.task_state)
        checks.add(
            "reply_claimed",
            observed.reply_status == 200 and bool(observed.reply_id),
            str(observed.reply_status),
        )
        checks.add("reply_nonempty", bool(observed.reply_text.strip()))
        checks.add(
            "reply_not_error_sentinel",
            not observed.sentinel,
            "error_sentinel" if observed.sentinel else "normal_reply",
        )
        checks.add(
            "single_outbox",
            len(observed.parts) == 1 and observed.parts[0][1] == "accepted",
            str(observed.parts),
        )
        if observed.scenario.external:
            # External replies are temporary by design: one event, no archived turn.
            checks.add(
                "single_temporary_event",
                observed.turns == 0 and observed.events == 1,
                f"turns={observed.turns} events={observed.events}",
            )
        else:
            checks.add("single_delivery", observed.turns == 1, str(observed.turns))
        checks.add("receipt_accepted", observed.receipt_status == 204, str(observed.receipt_status))
        checks.add(
            "receipt_idempotent",
            observed.receipt_replay_status == 204,
            str(observed.receipt_replay_status),
        )
        checks.add(
            "one_claim", observed.second_claim_status == 204, str(observed.second_claim_status)
        )
        checks.add(
            "duplicate_submit_stable",
            observed.duplicate_status in {202, 409}
            and observed.duplicate_task in {"", observed.task_id}
            and observed.duplicate_calls == len(observed.calls)
            and observed.duplicate_parts == len(observed.parts),
        )
        return checks

    def _success_checks(self, observed: _Observed) -> Checks:
        checks = self._delivery_checks(observed)
        evidence = self._evidence(observed)
        planning = evidence["planning_calls"]
        finals = evidence["final_calls"]
        key = observed.scenario.key
        if key in {"A", "DUAL"}:
            checks.add("no_pi_run", len(observed.new_runs) == 0, str(len(observed.new_runs)))
            checks.add("supplier_call_count", evidence["provider_calls"] == 1)
            checks.add("no_planning", planning == 0)
            checks.add("executed_legacy", evidence["executed_runtime"] == "legacy")
            checks.add("no_tool_evidence", not evidence["final_prompt_has_evidence"])
        elif key in {"B", "REQUEST"}:
            checks.add("one_pi_run", len(observed.new_runs) == 1)
            checks.add("new_run_ids_only", evidence["run_ids_new"])
            checks.add("no_fallback", evidence["fallback"] is False)
            expected_calls = 2 if key == "REQUEST" else 3
            expected_planning = 1 if key == "REQUEST" else 2
            checks.add("supplier_call_count", evidence["provider_calls"] == expected_calls)
            checks.add("planning_calls", planning == expected_planning)
            checks.add(
                "calculator_only",
                evidence["tool_names"] == ["calculator"],
                str(evidence["tool_names"]),
            )
            checks.add("calculator_executed", evidence["tool_rows"].get("calculator") == 1)
            checks.add("calculator_arguments", evidence["calculator_arguments_seen"])
            checks.add("calculator_result", evidence["calculator_result_seen"])
            checks.add("final_prompt_evidence", evidence["final_prompt_has_evidence"])
            checks.add("final_prompt_calculator", evidence["final_prompt_has_calculator"])
            checks.add(
                "metered_requests", evidence["metered_requests"] == evidence["provider_calls"]
            )
        elif key == "C":
            checks.add("one_pi_run", len(observed.new_runs) == 1)
            checks.add("new_run_ids_only", evidence["run_ids_new"])
            checks.add("no_fallback", evidence["fallback"] is False)
            checks.add("supplier_call_count", evidence["provider_calls"] == 4)
            checks.add("planning_calls", planning == 3)
            checks.add(
                "sequential_tools",
                evidence["tool_names"] == ["calculator", "datetime"],
                str(evidence["tool_names"]),
            )
            checks.add("second_planning_saw_first", evidence["second_planning_saw_first"])
            checks.add("calculator_executed", evidence["tool_rows"].get("calculator") == 1)
            checks.add("datetime_executed", evidence["tool_rows"].get("datetime") == 1)
            checks.add("datetime_real", evidence["datetime_real"])
            checks.add("final_prompt_evidence", evidence["final_prompt_has_evidence"])
            checks.add("final_prompt_calculator", evidence["final_prompt_has_calculator"])
            checks.add("final_prompt_datetime", evidence["final_prompt_has_datetime"])
            checks.add(
                "metered_requests", evidence["metered_requests"] == evidence["provider_calls"]
            )
        elif key in {"D", "DF"}:
            checks.add("one_pi_run", len(observed.new_runs) == 1)
            checks.add("new_run_ids_only", evidence["run_ids_new"])
            checks.add("no_fallback", evidence["fallback"] is False)
            checks.add(
                "executed_pi", evidence["executed_runtime"] == "pi", evidence["executed_runtime"]
            )
            checks.add(
                "pi_web_search_tool",
                "web_search" in evidence["tool_names"],
                str(evidence["tool_names"]),
            )
            checks.add(
                "real_source_urls", bool(evidence["source_urls"]), str(evidence["source_urls"][:3])
            )
            checks.add("final_prompt_evidence", evidence["final_prompt_has_evidence"])
            checks.add(
                "run_completed_or_budget_stop",
                evidence["run_status"] == "completed" or evidence["tool_budget_stop"],
                f"{evidence['run_status']} budget_stop={evidence['tool_budget_stop']}",
            )
            checks.add("no_protocol_leak", evidence["protocol_leak"] is False)
            checks.add("receipt", evidence["receipt_accepted"] is True)
            if key == "DF":
                checks.add(
                    "native_engine_actually_used",
                    evidence["engine_actually_used"] == "sillytavern",
                    evidence["engine_actually_used"],
                )
                checks.add("evidence_rows_once", evidence["evidence_rows_once"])
                checks.add(
                    "metered_requests", evidence["metered_requests"] == evidence["provider_calls"]
                )
        elif key == "F":
            checks.add("one_pi_run", len(observed.new_runs) == 1)
            checks.add("new_run_ids_only", evidence["run_ids_new"])
            checks.add("no_fallback", evidence["fallback"] is False)
            checks.add(
                "native_final", evidence["final_engine"] == "sillytavern", evidence["final_engine"]
            )
            checks.add("calculator_executed", evidence["tool_rows"].get("calculator") == 1)
            checks.add("datetime_executed", evidence["tool_rows"].get("datetime") == 1)
            checks.add(
                "no_duplicate_tool_execution",
                evidence["tool_rows"].get("calculator") == 1
                and evidence["tool_rows"].get("datetime") == 1,
                f"requests={evidence['tool_requests']} executions={evidence['tool_executions']}",
            )
            checks.add("second_planning_saw_first", evidence["second_planning_saw_first"])
            checks.add("final_prompt_evidence", evidence["final_prompt_has_evidence"])
            checks.add("final_prompt_calculator", evidence["final_prompt_has_calculator"])
            checks.add("receipt", evidence["receipt_accepted"] is True)
        elif key in {"TOKEN", "COST"}:
            checks.add("one_pi_run", len(observed.new_runs) == 1)
            checks.add("new_run_ids_only", evidence["run_ids_new"])
            checks.add("no_fallback", evidence["fallback"] is False)
            checks.add("final_only_call", evidence["provider_calls"] == 1)
            checks.add("planning_closed", planning == 0)
            checks.add("final_call_present", finals == 1)
            checks.add("no_tool_evidence", not evidence["final_prompt_has_evidence"])
            checks.add("metered_requests", evidence["metered_requests"] == 1)
        return checks

    def _negative_checks(self, observed: _Observed) -> Checks:
        checks = Checks()
        key = observed.scenario.key
        evidence = self._evidence(observed)
        if key == "ERROR":
            checks.add(
                "error_sentinel_delivered",
                observed.sentinel and bool(observed.reply_text.strip()),
                "error_sentinel" if observed.sentinel else "normal_reply",
            )
            checks.add(
                "final_call_error",
                bool(observed.calls and observed.calls[-1].get("error")),
                str(observed.calls[-1].get("error") if observed.calls else None),
            )
            checks.add("supplier_call_count", evidence["provider_calls"] == 3)
            checks.add("planning_calls", evidence["planning_calls"] == 2)
        else:
            checks.add(
                "duplicate_tool_detected",
                len([name for name in evidence["tool_names"] if name == "calculator"]) >= 2
                or evidence["tool_calls"] >= 2,
                str(evidence["tool_names"]),
            )
            checks.add("one_pi_run", len(observed.new_runs) == 1)
            checks.add("no_fallback", evidence["fallback"] is False)
            checks.add("supplier_call_count", evidence["provider_calls"] == 4)
            checks.add("planning_calls", evidence["planning_calls"] == 3)
        checks.add(
            "single_outbox",
            len(observed.parts) == 1 and observed.parts[0][1] == "accepted",
        )
        return checks

    def _grade(self, observed: _Observed) -> ScenarioResult:
        evidence = self._evidence(observed)
        if observed.error and observed.submitted != 202:
            checks = Checks()
            checks.add("http_202", False, observed.error)
            return ScenarioResult(
                observed.scenario.key,
                observed.scenario.label,
                FAIL,
                observed.scenario.expectation,
                observed.scenario.required,
                observed.scenario.channel,
                tuple(checks.items),
                evidence,
                observed.error,
            )
        if observed.scenario.expectation == "must_not_pass":
            checks = self._negative_checks(observed)
            matched = checks.ok
            reason = "" if matched else "negative control did not observe the rejected condition"
            return ScenarioResult(
                observed.scenario.key,
                observed.scenario.label,
                PASS if matched else FAIL,
                observed.scenario.expectation,
                observed.scenario.required,
                observed.scenario.channel,
                tuple(checks.items),
                evidence | {"would_pass": False if matched else None},
                reason,
            )
        checks = self._success_checks(observed)
        first = next((item for item in checks.items if not item.ok), None)
        return ScenarioResult(
            observed.scenario.key,
            observed.scenario.label,
            PASS if checks.ok else FAIL,
            observed.scenario.expectation,
            observed.scenario.required,
            observed.scenario.channel,
            tuple(checks.items),
            evidence | {"would_pass": checks.ok},
            first.detail if first else "",
        )

    async def run(self) -> AcceptanceReport:
        results: list[ScenarioResult] = []
        harness = {
            "worker_script": str(self.worker_script),
            "worker_present": self.worker_script.is_file(),
            "node": self.node,
            "node_present": bool(shutil.which(self.node)),
            "fake_provider": self.fake is not None,
            "injected_model": self.provided_model is not None,
        }
        ready, reason = self._worker_ready()
        if not ready:
            for key in self.selected:
                scenario = SCENARIOS[key]
                results.append(
                    ScenarioResult(
                        scenario.key,
                        scenario.label,
                        BLOCKED,
                        scenario.expectation,
                        scenario.required,
                        scenario.channel,
                        (Check("harness_ready", False, reason),),
                        {},
                        reason,
                    )
                )
            return AcceptanceReport(tuple(results), harness)
        owner = self.root is None
        if self.root is None:
            import tempfile

            self.root = Path(tempfile.mkdtemp(prefix="d16-s237-core-http-"))
            self._created_root = True
        try:
            for name, overrides, keys in GROUPS:
                chosen = tuple(SCENARIOS[key] for key in keys if key in self.selected)
                if not chosen:
                    continue
                completed = 0
                try:
                    async with self._group(name, overrides, chosen) as core:
                        for scenario in chosen:
                            try:
                                observed = await self._run_scenario(core, scenario)
                            except Exception as error:  # noqa: BLE001 - record, never crash the gate
                                results.append(
                                    ScenarioResult(
                                        scenario.key,
                                        scenario.label,
                                        FAIL,
                                        scenario.expectation,
                                        scenario.required,
                                        scenario.channel,
                                        (Check("scenario_completed", False, type(error).__name__),),
                                        {},
                                        type(error).__name__,
                                    )
                                )
                                completed += 1
                                continue
                            results.append(self._grade(observed))
                            completed += 1
                except Exception as error:  # noqa: BLE001 - harness setup must stay reportable
                    reason = f"group setup failed: {type(error).__name__}"
                    for scenario in chosen[completed:]:
                        results.append(
                            ScenarioResult(
                                scenario.key,
                                scenario.label,
                                BLOCKED,
                                scenario.expectation,
                                scenario.required,
                                scenario.channel,
                                (Check("group_ready", False, type(error).__name__),),
                                {},
                                reason,
                            )
                        )
        finally:
            if owner and self._created_root and self.root is not None:
                shutil.rmtree(self.root, ignore_errors=True)
        return AcceptanceReport(tuple(results), harness)


async def run_http_acceptance(
    *,
    root: Path | None = None,
    scenarios: tuple[str, ...] | None = None,
    worker_script: Path | None = None,
    node: str = "node",
    timeout: float = 60.0,
    model=None,
    base_settings: Settings | None = None,
    search_hook=None,
    required: tuple[str, ...] = (),
) -> AcceptanceReport:
    """Run the S237 HTTP acceptance and return a sanitized report."""

    runner = CoreHttpAcceptance(
        root=root,
        scenarios=scenarios,
        worker_script=worker_script,
        node=node,
        timeout=timeout,
        model=model,
        base_settings=base_settings,
        search_hook=search_hook,
    )
    report = await runner.run()
    if required:
        seen = {result.scenario for result in report.results}
        missing = tuple(key for key in required if key not in seen)
        if missing:
            report = replace(report, missing_required=missing)
    return report


def _parse_args(argv: list[str] | None = None) -> argparse.Namespace:
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument(
        "--scenario",
        choices=ALL_SCENARIO_ORDER,
        action="append",
        help="repeat to select scenarios; default is the full S237 suite",
    )
    parser.add_argument("--worker-script", type=Path, default=DEFAULT_WORKER)
    parser.add_argument("--node", default="node")
    parser.add_argument("--timeout", type=float, default=60.0)
    parser.add_argument("--root", type=Path, help="parent directory for isolated state")
    parser.add_argument("--result-file", type=Path)
    parser.add_argument("--json", action="store_true", help="print the sanitized JSON report")
    return parser.parse_args(argv)


def emit_report(
    report: AcceptanceReport,
    *,
    result_file: Path | None = None,
    as_json: bool = False,
    title: str = "S237 isolated Core HTTP acceptance (Fake Provider, no network)",
) -> int:
    """Write and print one sanitized report; return the process exit code."""

    payload = report.as_dict()
    if result_file:
        result_file.write_text(json.dumps(payload, ensure_ascii=False, indent=2))
    if as_json:
        print(json.dumps(payload, ensure_ascii=False))
    else:
        print(title)
        print("harness=", json.dumps(report.harness, ensure_ascii=False))
        for result in report.results:
            print(
                f"{result.scenario} {result.status} expect={result.expectation} "
                f"channel={result.channel} calls={result.evidence.get('provider_calls')} "
                f"tools={result.evidence.get('tool_names')} "
                f"configured={result.evidence.get('configured_runtime')} "
                f"executed={result.evidence.get('executed_runtime')}"
                + (
                    f" would_pass={result.evidence.get('would_pass')}"
                    if result.evidence.get("would_pass") is not None
                    else ""
                )
                + (f" reason={result.reason}" if result.reason else "")
            )
        print(
            f"summary total={len(report.results)} passed="
            f"{sum(item.status == PASS for item in report.results)} "
            f"failed={len(report.failures)} blocked={len(report.blocked)}"
        )
    return report.exit_code


def main(argv: list[str] | None = None) -> int:
    args = _parse_args(argv)
    report = asyncio.run(
        run_http_acceptance(
            root=args.root,
            scenarios=tuple(args.scenario) if args.scenario else None,
            worker_script=args.worker_script,
            node=args.node,
            timeout=args.timeout,
        )
    )
    return emit_report(report, result_file=args.result_file, as_json=args.json)


if __name__ == "__main__":
    raise SystemExit(main(sys.argv[1:]))
