import asyncio
import os
import shutil
import signal
import sys
from pathlib import Path
from types import SimpleNamespace

import pytest

from bigfatfish.agent.pi_runtime import (
    PiRuntime,
    PiUnavailable,
    completion_payload,
    pi_messages_to_chat,
    validate_handshake,
)
from bigfatfish.model import Completion, ToolCall
from bigfatfish.settings import Settings

SCRIPT = Path(__file__).resolve().parents[1] / "runtimes/pi/src/main.ts"
pytestmark = pytest.mark.skipif(
    not SCRIPT.is_file() or not shutil.which("node"), reason="Pi worker/Node not installed"
)


def settings() -> Settings:
    return Settings(
        _env_file=None,
        pi_runtime_enabled=True,
        pi_worker_script=SCRIPT,
        agent_timeout=15,
        agent_model_loops=3,
        agent_tool_calls=3,
    )


def fake_settings() -> Settings:
    """Settings that satisfy ``available`` without starting a real Worker."""
    return Settings(
        _env_file=None,
        pi_runtime_enabled=True,
        pi_worker_script=Path(__file__).resolve(),
        pi_worker_command=sys.executable,
        agent_timeout=5,
        agent_model_loops=2,
        agent_tool_calls=2,
    )


def handshake_info(**overrides) -> dict:
    info = {
        "protocol_version": "1.0",
        "pi_agent_core_version": "1.8.0",
        "pi_ai_version": "1.8.0",
        "versions_match_pin": True,
        "capabilities": {
            "model_rpc": "model.complete",
            "tool_rpc": "tool.execute",
            "cancel": True,
        },
    }
    info.update(overrides)
    return info


def handshake_health(**overrides) -> dict:
    health = {"status": "ok", "initialized": True, "shutting_down": False}
    health.update(overrides)
    return health


class FakeWorkerBridge:
    """Bridge-shaped fake used for protocol and lifecycle failures."""

    def __init__(self, info=None, health=None, *, pid: int = 4321) -> None:
        self.info = handshake_info() if info is None else info
        self.health_payload = handshake_health() if health is None else health
        self.pid = pid
        self.restarts = 0
        self.running = False
        self.last_error = None
        self.active_runs = 0
        self.pending = 0
        self.start_calls = 0
        self.initialize_calls = 0
        self.health_calls = 0
        self.close_calls = 0
        self.start_gate: asyncio.Event | None = None
        self.initialize_gate: asyncio.Event | None = None
        self.health_gate: asyncio.Event | None = None
        self.initialize_error: Exception | None = None
        self.health_error: Exception | None = None

    async def start(self) -> None:
        self.start_calls += 1
        if self.start_gate is not None:
            await self.start_gate.wait()
        self.running = True

    def status(self):
        return SimpleNamespace(
            running=self.running,
            pid=self.pid if self.running else None,
            restarts=self.restarts,
            last_error=self.last_error,
            active_runs=self.active_runs,
            pending=self.pending,
        )

    async def initialize(self):
        self.initialize_calls += 1
        if self.initialize_error is not None:
            raise self.initialize_error
        if self.initialize_gate is not None:
            await self.initialize_gate.wait()
        return dict(self.info)

    async def health(self):
        self.health_calls += 1
        if self.health_error is not None:
            raise self.health_error
        if self.health_gate is not None:
            await self.health_gate.wait()
        return dict(self.health_payload)

    async def close(self) -> None:
        self.close_calls += 1
        self.running = False

    def crash(self) -> None:
        self.running = False
        self.last_error = "worker exited unexpectedly"

    def revive(self, *, pid: int, restarts: int, info=None, health=None) -> None:
        self.running = True
        self.pid = pid
        self.restarts = restarts
        self.last_error = None
        if info is not None:
            self.info = info
        if health is not None:
            self.health_payload = health


def fake_runtime(bridge: FakeWorkerBridge) -> PiRuntime:
    runtime = PiRuntime(fake_settings())
    runtime.bridge = bridge
    return runtime


async def wait_until(predicate, timeout: float = 3.0) -> None:
    loop = asyncio.get_running_loop()
    deadline = loop.time() + timeout
    while loop.time() < deadline:
        if predicate():
            return
        await asyncio.sleep(0.02)
    raise AssertionError("condition was not met before timeout")


async def run_fake_plan(runtime: PiRuntime, run_id: str):
    async def model(messages, tools, max_tokens):
        return {
            "text": "ok",
            "tool_calls": [],
            "usage": {"input": 1, "output": 1},
            "model": "fake",
            "finish_reason": "stop",
        }

    async def tool(name, arguments):
        return {"content": "", "is_error": False}

    return await runtime.plan(
        run_id=run_id,
        messages=[
            {"role": "system", "content": "test"},
            {"role": "user", "content": "hello"},
        ],
        tools=[],
        model_complete=model,
        tool_execute=tool,
        max_model_calls=1,
        max_tool_calls=1,
        max_tokens=16,
    )


def test_pi_messages_drop_thinking_and_convert_tools():
    messages = [
        {"role": "system", "content": "system"},
        {"role": "user", "content": "question"},
        {
            "role": "assistant",
            "content": [
                {"type": "thinking", "thinking": "never persist this"},
                {"type": "text", "text": "checking"},
                {
                    "type": "toolCall",
                    "id": "call-1",
                    "name": "calculator",
                    "arguments": {"expression": "2+2"},
                },
            ],
        },
        {
            "role": "toolResult",
            "toolCallId": "call-1",
            "content": [{"type": "text", "text": "4"}],
        },
    ]
    chat = pi_messages_to_chat(messages)
    assert chat[2]["role"] == "assistant"
    assert chat[2]["content"] == "checking"
    assert chat[2]["tool_calls"][0]["id"] == "call-1"
    assert chat[3] == {"role": "tool", "tool_call_id": "call-1", "content": "4"}
    assert "never persist this" not in str(chat)


def test_completion_payload_maps_usage_and_tools():
    completion = Completion(
        "",
        21,
        4,
        (ToolCall("call-1", "calculator", '{"expression":"2+2"}'),),
        model_version="actual-model",
        finish_reason="tool_calls",
    )
    payload = completion_payload(completion, "configured-model")
    assert payload["model"] == "actual-model"
    assert payload["finish_reason"] == "tool_calls"
    assert payload["tool_calls"] == [
        {"id": "call-1", "name": "calculator", "arguments": '{"expression":"2+2"}'}
    ]
    assert payload["usage"] == {"input": 21, "output": 4}


async def test_pi_runtime_executes_real_pi_loop_with_fake_model_and_tool():
    runtime = PiRuntime(settings())
    calls = []

    async def model(messages, tools, max_tokens):
        calls.append("model")
        if len(calls) == 1:
            return {
                "text": "",
                "tool_calls": [
                    {"id": "call-1", "name": "calculator", "arguments": '{"expression":"2+2"}'}
                ],
                "usage": {"input": 20, "output": 5},
                "model": "fake-model",
                "finish_reason": "tool_calls",
            }
        return {
            "text": "4",
            "tool_calls": [],
            "usage": {"input": 30, "output": 2},
            "model": "fake-model",
            "finish_reason": "stop",
        }

    async def tool(name, arguments):
        calls.append("tool")
        assert name == "calculator" and arguments == {"expression": "2+2"}
        return {"content": "4", "details": {"value": 4}, "is_error": False}

    try:
        result = await runtime.plan(
            run_id="test-run",
            messages=[
                {"role": "system", "content": "You are a test agent."},
                {"role": "user", "content": "2+2"},
            ],
            tools=[
                {
                    "name": "calculator",
                    "label": "Calculator",
                    "description": "math",
                    "parameters": {
                        "type": "object",
                        "properties": {"expression": {"type": "string"}},
                        "required": ["expression"],
                    },
                }
            ],
            model_complete=model,
            tool_execute=tool,
            max_model_calls=3,
            max_tool_calls=3,
            max_tokens=32,
        )
    finally:
        await runtime.close()

    assert result.status == "completed"
    assert result.model_calls == 2
    assert result.tool_calls == 1
    assert calls == ["model", "tool", "model"]
    assert runtime.last_runs[-1].status == "completed"


async def test_agent_runtime_pi_plan_routes_model_and_tools(monkeypatch):
    from types import SimpleNamespace

    from bigfatfish.agent.pi_runtime import PiRunResult
    from bigfatfish.agent.runtime import AgentRuntime, EvidenceContext
    from bigfatfish.agent.tools import CalcArgs, Context, Registry, Result, Tool, calculate
    from bigfatfish.budget import ModelSnapshot
    from bigfatfish.model import Completion, ModelRates, ToolCall
    from bigfatfish.settings import Settings

    agent = object.__new__(AgentRuntime)
    agent.settings = Settings(
        _env_file=None,
        agent_model_loops=2,
        agent_tool_calls=2,
        agent_timeout=10,
    )
    provider_model = SimpleNamespace(
        name="test-model", capabilities=SimpleNamespace(function_calling=True)
    )
    agent.budget = SimpleNamespace(
        model=provider_model,
        snapshot=lambda: ModelSnapshot(provider_model, ModelRates(1, 1)),
    )

    async def fake_model(user, messages, authorized, revision, **options):
        assert messages[-1]["role"] == "user"
        assert options["tools"][0]["function"]["name"] == "calculator"
        return Completion(
            "",
            10,
            2,
            (ToolCall("call-1", "calculator", '{"expression":"2+2"}'),),
            model_version="test-model",
            finish_reason="tool_calls",
        )

    agent.model_request = fake_model
    calls = []

    class FakePi:
        available = True

        async def plan(self, **kwargs):
            calls.append("model")
            await kwargs["model_complete"](
                [{"role": "system", "content": "planner"}, {"role": "user", "content": "2+2"}],
                kwargs["tools"],
                32,
            )
            calls.append("tool")
            result = await kwargs["tool_execute"]("calculator", {"expression": "2+2"})
            assert result["is_error"] is False
            return PiRunResult(status="completed", stop_reason="stop", model_calls=1, tool_calls=1)

    agent.pi_runtime = FakePi()
    registry = Registry(
        Tool(
            "calculator",
            "math",
            CalcArgs,
            lambda args: __import__("asyncio").sleep(0, Result(str(calculate(args)))),
            "numeric",
        )
    )
    evidence = EvidenceContext()
    ctx = Context("user", "persona", "request", frozenset({"calculator"}), "Asia/Shanghai", 2)

    async def invoke(name, raw):
        seen = Result("4", structure={"value": 4})
        evidence.results.append((name, seen))
        return seen

    async def authorized():
        return True

    target = SimpleNamespace(kind="calculation_plan", raw="2+2")
    outcome = await agent.pi_plan(
        "user", target, ctx, registry, evidence, invoke, authorized, 1, {"calculator"}
    )
    assert outcome.tool_calls == 1
    assert evidence.planned is True
    assert evidence.model_calls == 1
    assert evidence.results[0][0] == "calculator"
    assert calls == ["model", "tool"]


async def test_admin_can_switch_to_pi_and_back(tmp_path):
    from test_d13_unified_fastapi import KEY, TOKENS, client, setup_core
    from test_unified_core_v2 import SyntheticModel, provision

    from bigfatfish.store import Store
    from bigfatfish.unified.api import create_app

    base = provision(tmp_path)
    settings = base.model_copy(
        update={
            "pi_runtime_enabled": True,
            "pi_worker_script": SCRIPT,
            "agent_timeout": 10,
        }
    )
    async with Store.open(tmp_path / "qq.sqlite3") as qq, Store.open(tmp_path / "wx.sqlite3") as wx:
        directory = await setup_core(settings, qq, wx, SyntheticModel())
        app = create_app(directory, TOKENS, admin_key=KEY)
        async with client(app) as http:
            login = await http.post(
                "/v2/admin/login",
                headers={"Origin": "http://127.0.0.1:8810"},
                json={"credential": KEY},
            )
            assert login.status_code == 200
            csrf = login.json()["csrf"]
            headers = {"Origin": "http://127.0.0.1:8810", "X-CSRF-Token": csrf}
            assert (await http.get("/v2/admin/runtime")).json()["active"] == "legacy"
            for target in ("pi", "legacy"):
                body = {"action": "runtime_switch", "runtime": target}
                nonce = await http.post("/v2/admin/confirmation", headers=headers, json=body)
                assert nonce.status_code == 200
                response = await http.post(
                    "/v2/admin/operations", headers=headers, json=body | nonce.json()
                )
                assert response.status_code == 200
                assert response.json()["active"] == target


async def test_legacy_and_pi_plan_same_fake_task(tmp_path):
    from types import SimpleNamespace

    from bigfatfish.agent.runtime import AgentRuntime, EvidenceContext
    from bigfatfish.agent.tools import CalcArgs, Context, Registry, Result, Tool, calculate
    from bigfatfish.budget import ModelSnapshot
    from bigfatfish.model import Completion, ModelRates, ToolCall
    from bigfatfish.settings import Settings

    settings = Settings(
        _env_file=None,
        pi_runtime_enabled=True,
        pi_worker_script=SCRIPT,
        agent_model_loops=2,
        agent_tool_calls=2,
        agent_timeout=10,
    )
    agent = object.__new__(AgentRuntime)
    agent.settings = settings
    provider_model = SimpleNamespace(
        name="test-model",
        capabilities=SimpleNamespace(function_calling=True),
    )
    agent.budget = SimpleNamespace(
        model=provider_model,
        snapshot=lambda: ModelSnapshot(provider_model, ModelRates(1, 1)),
    )
    agent.pi_runtime = PiRuntime(settings)
    agent.runtime_mode = "legacy"
    counter = {"model": 0}

    async def fake_model(user, messages, authorized, revision, **options):
        counter["model"] += 1
        if counter["model"] % 2 == 1:
            return Completion(
                "",
                10,
                2,
                (ToolCall("call-1", "calculator", '{"expression":"2+2"}'),),
                model_version="test-model",
                finish_reason="tool_calls",
            )
        return Completion("done", 20, 3, model_version="test-model", finish_reason="stop")

    agent.model_request = fake_model
    registry = Registry(Tool("calculator", "math", CalcArgs, calculate, "numeric"))
    target = SimpleNamespace(kind="calculation_plan", raw="2+2")

    def context():
        return Context("user", "persona", "request", frozenset({"calculator"}), "Asia/Shanghai", 2)

    async def invoke_factory(evidence):
        async def invoke(name, raw):
            seen = Result("4", structure={"value": 4})
            evidence.results.append((name, seen))
            return seen

        return invoke

    async def authorized():
        return True

    legacy = EvidenceContext()
    await agent.plan(
        "user", target, context(), registry, legacy, await invoke_factory(legacy), authorized, 1
    )
    model_calls_legacy = counter["model"]
    legacy_results = len(legacy.results)

    counter["model"] = 0
    agent.runtime_mode = "pi"
    pi = EvidenceContext()
    outcome = await agent.pi_plan(
        "user",
        target,
        context(),
        registry,
        pi,
        await invoke_factory(pi),
        authorized,
        1,
        {"calculator"},
    )
    await agent.close()

    assert legacy_results == pi.results.__len__() == 1
    assert outcome.tool_calls == 1
    assert model_calls_legacy == counter["model"] == 2


async def test_failed_pi_after_model_attempt_does_not_fallback(tmp_path):
    from types import SimpleNamespace

    from bigfatfish.agent.pi_runtime import PiRunResult
    from bigfatfish.agent.runtime import AgentRuntime, EvidenceContext
    from bigfatfish.agent.tools import CalcArgs, Context, Registry, Result, Tool, calculate
    from bigfatfish.budget import ModelSnapshot
    from bigfatfish.model import Completion, ModelRates
    from bigfatfish.settings import Settings

    settings = Settings(_env_file=None, agent_model_loops=2, agent_tool_calls=2, agent_timeout=5)
    agent = object.__new__(AgentRuntime)
    agent.settings = settings
    provider = SimpleNamespace(name="m", capabilities=SimpleNamespace(function_calling=True))
    agent.budget = SimpleNamespace(
        model=provider, snapshot=lambda: ModelSnapshot(provider, ModelRates(1, 1))
    )
    calls = {"model": 0}

    async def fake_model(user, messages, authorized, revision, **options):
        calls["model"] += 1
        return Completion("", 10, 2, model_version="m", finish_reason="stop")

    class FakePi:
        available = True

        async def plan(self, **kwargs):
            await kwargs["model_complete"](
                [{"role": "system", "content": "plan"}, {"role": "user", "content": "2+2"}],
                kwargs["tools"],
                32,
            )
            return PiRunResult(status="failed", model_attempts=1, tool_attempts=0)

    agent.model_request = fake_model
    agent.pi_runtime = FakePi()
    agent.runtime_mode = "pi"
    evidence = EvidenceContext()
    registry = Registry(Tool("calculator", "math", CalcArgs, calculate, "numeric"))
    ctx = Context("u", "p", "r", frozenset({"calculator"}), "Asia/Shanghai", 2)
    target = SimpleNamespace(kind="calculation_plan", raw="2+2")

    async def invoke(name, raw):
        seen = Result("4")
        evidence.results.append((name, seen))
        return seen

    async def authorized():
        return True

    await agent.plan("u", target, ctx, registry, evidence, invoke, authorized, 1)
    assert calls["model"] == 1
    assert evidence.model_attempted is True
    assert evidence.fallback is False


async def test_pi_unavailable_before_attempt_falls_back(tmp_path):
    from types import SimpleNamespace

    from bigfatfish.agent.pi_runtime import PiUnavailable
    from bigfatfish.agent.runtime import AgentRuntime, EvidenceContext
    from bigfatfish.agent.tools import CalcArgs, Context, Registry, Result, Tool, calculate
    from bigfatfish.budget import ModelSnapshot
    from bigfatfish.model import Completion, ModelRates
    from bigfatfish.settings import Settings

    settings = Settings(_env_file=None, agent_model_loops=2, agent_tool_calls=2, agent_timeout=5)
    agent = object.__new__(AgentRuntime)
    agent.settings = settings
    provider = SimpleNamespace(name="m", capabilities=SimpleNamespace(function_calling=True))
    agent.budget = SimpleNamespace(
        model=provider, snapshot=lambda: ModelSnapshot(provider, ModelRates(1, 1))
    )
    calls = {"model": 0}

    async def fake_model(user, messages, authorized, revision, **options):
        calls["model"] += 1
        return Completion("done", 10, 2, model_version="m", finish_reason="stop")

    class FakePi:
        available = True

        async def plan(self, **kwargs):
            raise PiUnavailable("startup failed")

    agent.model_request = fake_model
    agent.pi_runtime = FakePi()
    agent.runtime_mode = "pi"
    evidence = EvidenceContext()
    registry = Registry(Tool("calculator", "math", CalcArgs, calculate, "numeric"))
    ctx = Context("u", "p", "r", frozenset({"calculator"}), "Asia/Shanghai", 2)
    target = SimpleNamespace(kind="calculation_plan", raw="2+2")

    async def invoke(name, raw):
        return Result("4")

    async def authorized():
        return True

    await agent.plan("u", target, ctx, registry, evidence, invoke, authorized, 1)
    assert calls["model"] == 1
    assert evidence.fallback is True
    assert evidence.model_attempted is True


async def test_pi_worker_health_and_cleanup():
    runtime = PiRuntime(settings())
    try:
        info = await runtime.validate()
        assert info["pi_agent_core_version"] == "1.8.0"
        status = runtime.status()
        assert status["initialized"] is True
        assert status["running"] is True
        assert status["pid"]
        assert status["sdk_version"] == "1.8.0"
        assert status["protocol_version"] == "1.0"
        assert status["health"] == "ready"
        assert status["health_state"] == "ready"
        assert status["active_runs"] == 0
        assert status["validated_at"]
        assert status["max_concurrent_runs"] == 2
    finally:
        await runtime.close()
    status = runtime.status()
    assert status["running"] is False
    assert status["pid"] is None
    assert status["health"] == "stopped"


async def test_worker_crash_forces_new_handshake_and_next_task_succeeds():
    import os
    import signal

    runtime = PiRuntime(settings())
    try:
        await runtime.validate()
        first = runtime.status()
        assert first["initialized_pid"]
        os.kill(first["initialized_pid"], signal.SIGKILL)
        await asyncio.sleep(0.3)
        await runtime.validate()
        second = runtime.status()
        assert second["initialized"] is True
        assert second["initialized_pid"] != first["initialized_pid"]
        assert second["worker_generation"] > first["worker_generation"]

        async def model(messages, tools, max_tokens):
            return {
                "text": "ok",
                "tool_calls": [],
                "usage": {"input": 1, "output": 1},
                "model": "fake",
                "finish_reason": "stop",
            }

        async def tool(name, arguments):
            return {"content": "unused", "is_error": False}

        result = await runtime.plan(
            run_id="after-crash",
            messages=[
                {"role": "system", "content": "test"},
                {"role": "user", "content": "hello"},
            ],
            tools=[],
            model_complete=model,
            tool_execute=tool,
            max_model_calls=1,
            max_tool_calls=1,
            max_tokens=16,
        )
        assert result.status == "completed"
    finally:
        await runtime.close()


@pytest.mark.parametrize(
    ("status", "stage", "started", "should_fallback"),
    [
        ("failed", "startup", False, True),
        ("failed", "handshake", False, True),
        ("failed", "handshake", True, False),
        ("failed", "execution", True, False),
        ("cancelled", "execution", True, False),
        ("timeout", "execution", True, False),
    ],
)
async def test_pi_failure_stage_controls_legacy_fallback(status, stage, started, should_fallback):
    from types import SimpleNamespace

    from bigfatfish.agent.pi_runtime import PiRunResult
    from bigfatfish.agent.runtime import AgentRuntime, EvidenceContext
    from bigfatfish.agent.tools import CalcArgs, Context, Registry, Result, Tool, calculate
    from bigfatfish.budget import ModelSnapshot, TurnExecutionBudget
    from bigfatfish.model import Completion, ModelRates
    from bigfatfish.settings import Settings

    settings = Settings(_env_file=None, agent_model_loops=2, agent_tool_calls=2, agent_timeout=5)
    agent = object.__new__(AgentRuntime)
    agent.settings = settings
    provider = SimpleNamespace(name="m", capabilities=SimpleNamespace(function_calling=True))
    agent.budget = SimpleNamespace(
        model=provider, snapshot=lambda: ModelSnapshot(provider, ModelRates(1, 1))
    )
    calls = {"model": 0}

    async def fake_model(user, messages, authorized, revision, **options):
        calls["model"] += 1
        return Completion("done", 10, 2, model_version="m", finish_reason="stop")

    class FakePi:
        available = True

        async def plan(self, **kwargs):
            if started:
                kwargs["on_start"]()
            return PiRunResult(status=status, failure_stage=stage)

    agent.model_request = fake_model
    agent.pi_runtime = FakePi()
    agent.runtime_mode = "pi"
    evidence = EvidenceContext()
    registry = Registry(Tool("calculator", "math", CalcArgs, calculate, "numeric"))
    ctx = Context("u", "p", "r", frozenset({"calculator"}), "Asia/Shanghai", 2)
    target = SimpleNamespace(kind="calculation_plan", raw="2+2")

    async def invoke(name, raw):
        return Result("4")

    async def authorized():
        return True

    turn = TurnExecutionBudget("test", 3, 1000, 500)
    await agent.plan("u", target, ctx, registry, evidence, invoke, authorized, 1, turn=turn)
    assert turn.pi_requested and turn.pi_started is started and turn.pi_outcome == status
    assert turn.fallback_reason == (stage if should_fallback else None)
    assert turn.actual_path == ("legacy" if should_fallback else "pi")
    assert evidence.fallback is should_fallback
    assert calls["model"] == (1 if should_fallback else 0)


def test_validate_handshake_binds_pid_and_generation():
    result = validate_handshake(handshake_info(), handshake_health(), pid=123, generation=4)
    assert result == {
        "pid": 123,
        "generation": 4,
        "protocol_version": "1.0",
        "pi_agent_core_version": "1.8.0",
        "pi_ai_version": "1.8.0",
        "versions_match_pin": True,
    }
    with pytest.raises(PiUnavailable):
        validate_handshake(handshake_info(), handshake_health(), pid=None, generation=4)
    with pytest.raises(PiUnavailable):
        validate_handshake(handshake_info(), handshake_health(), pid=123, generation=0)


async def test_validate_twice_keeps_both_ready():
    runtime = PiRuntime(settings())
    try:
        first = await runtime.validate()
        assert runtime._starting is False
        assert runtime.status()["health"] == "ready"
        second = await runtime.validate()
        assert runtime._starting is False
        assert second["validation"]["pid"] == first["validation"]["pid"]
        status = runtime.status()
        assert status["initialized"] is True
        assert status["health"] == "ready"
        assert status["health_state"] == "ready"
        assert status["initialized_pid"] == status["pid"]
    finally:
        await runtime.close()


async def test_three_tasks_leave_runtime_ready():
    runtime = PiRuntime(settings())
    try:
        expected = None
        for index in range(3):
            result = await run_fake_plan(runtime, f"ready-{index}")
            assert result.status == "completed"
            assert runtime._starting is False
            status = runtime.status()
            assert status["health"] == "ready"
            assert status["initialized"] is True
            if expected is None:
                expected = status
            else:
                assert status["pid"] == expected["pid"]
                assert status["worker_generation"] == expected["worker_generation"]
                assert status["restarts"] == expected["restarts"]
    finally:
        await runtime.close()


async def test_initialize_exception_clears_starting_flag():
    bridge = FakeWorkerBridge()
    bridge.initialize_error = RuntimeError("synthetic initialize failure")
    runtime = fake_runtime(bridge)
    try:
        with pytest.raises(RuntimeError, match="synthetic initialize failure"):
            await runtime.validate()
        assert runtime._starting is False
        status = runtime.status()
        assert status["initialized"] is False
        assert status["health"] != "ready"
    finally:
        await runtime.close()


@pytest.mark.parametrize("stage", ["start", "initialize", "health"])
async def test_cancelled_handshake_clears_starting_flag(stage):
    bridge = FakeWorkerBridge()
    gate = asyncio.Event()
    setattr(bridge, f"{stage}_gate", gate)
    runtime = fake_runtime(bridge)
    try:
        task = asyncio.create_task(runtime.validate())
        await wait_until(lambda: getattr(bridge, f"{stage}_calls") == 1)
        assert runtime._starting is True
        task.cancel()
        with pytest.raises(asyncio.CancelledError):
            await task
        assert runtime._starting is False
        status = runtime.status()
        assert status["initialized"] is False
        assert status["health"] != "ready"
    finally:
        await runtime.close()


async def test_worker_exit_does_not_leave_initialized_state():
    runtime = PiRuntime(settings())
    try:
        await runtime.validate()
        pid = runtime.status()["initialized_pid"]
        assert pid
        os.kill(pid, signal.SIGKILL)
        await wait_until(lambda: runtime.bridge is not None and not runtime.bridge.running)
        status = runtime.status()
        assert status["initialized"] is False
        assert status["initialized_pid"] is None
        assert status["sdk_version"] is None
        assert status["protocol_version"] is None
        assert status["validated_at"] is None
        assert status["health"] != "ready"
        assert status["health"] in {"stopped", "starting"}
        assert runtime._starting is False
        # Observing status must never respawn the crashed Worker.
        await asyncio.sleep(0.1)
        assert runtime.bridge is not None
        assert runtime.bridge.running is False
    finally:
        await runtime.close()


async def test_cancelled_task_skips_health_and_starts_no_worker():
    runtime = PiRuntime(settings())
    try:
        await runtime.validate()
        first = runtime.status()
        health_calls: list[int] = []
        original_health = runtime.bridge.health

        async def recording_health(*args, **kwargs):
            health_calls.append(1)
            return await original_health(*args, **kwargs)

        runtime.bridge.health = recording_health
        health_calls.clear()
        model_started = asyncio.Event()

        async def model(messages, tools, max_tokens):
            model_started.set()
            await asyncio.Event().wait()

        async def tool(name, arguments):
            return {"content": "", "is_error": False}

        task = asyncio.create_task(
            runtime.plan(
                run_id="cancelled-task",
                messages=[
                    {"role": "system", "content": "test"},
                    {"role": "user", "content": "hello"},
                ],
                tools=[],
                model_complete=model,
                tool_execute=tool,
                max_model_calls=1,
                max_tool_calls=1,
                max_tokens=16,
            )
        )
        await asyncio.wait_for(model_started.wait(), timeout=5)
        task.cancel()
        with pytest.raises(asyncio.CancelledError):
            await task
        assert health_calls == []
        assert runtime._starting is False
        await asyncio.sleep(0.1)
        status = runtime.status()
        assert status["running"] is True
        assert status["pid"] == first["pid"]
        assert status["restarts"] == first["restarts"]
        assert status["worker_generation"] == first["worker_generation"]
        assert status["health"] == "ready"
    finally:
        await runtime.close()


async def test_crashed_worker_restarts_only_on_next_task():
    runtime = PiRuntime(settings())
    try:
        await runtime.validate()
        first = runtime.status()
        os.kill(first["initialized_pid"], signal.SIGKILL)
        await wait_until(lambda: runtime.bridge is not None and not runtime.bridge.running)
        await asyncio.sleep(0.1)
        assert runtime.bridge is not None
        assert runtime.bridge.running is False
        assert runtime.status()["initialized"] is False

        result = await run_fake_plan(runtime, "after-crash-task")
        assert result.status == "completed"
        status = runtime.status()
        assert status["running"] is True
        assert status["initialized"] is True
        assert status["pid"] != first["pid"]
        assert status["worker_generation"] > first["worker_generation"]
    finally:
        await runtime.close()


async def test_auto_restart_with_incompatible_protocol_is_rejected():
    bridge = FakeWorkerBridge(handshake_info(), handshake_health())
    runtime = fake_runtime(bridge)
    try:
        await runtime.validate()
        first = runtime.status()
        assert first["health"] == "ready"
        bridge.crash()
        assert runtime.status()["initialized"] is False
        bridge.revive(
            pid=9001,
            restarts=1,
            info=handshake_info(protocol_version="2.0"),
        )
        with pytest.raises(PiUnavailable):
            await runtime.validate()
        assert bridge.start_calls == 2
        assert runtime._starting is False
        status = runtime.status()
        assert status["initialized"] is False
        assert status["health"] != "ready"
        assert status["pid"] == 9001
        # A rejected handshake never advances the validated generation.
        assert status["worker_generation"] == first["worker_generation"]
    finally:
        await runtime.close()


async def test_force_validate_bypasses_cached_handshake():
    bridge = FakeWorkerBridge()
    runtime = fake_runtime(bridge)
    try:
        first = await runtime.validate()
        assert bridge.initialize_calls == 1
        assert bridge.health_calls == 1
        cached = await runtime.validate()
        assert bridge.initialize_calls == 1
        assert bridge.health_calls == 1
        assert cached["validation"]["pid"] == first["validation"]["pid"]
        assert runtime.status()["health"] == "ready"

        forced = await runtime.validate(force=True)
        assert bridge.initialize_calls == 2
        assert bridge.health_calls == 2
        assert forced["validation"]["generation"] == first["validation"]["generation"]
        assert runtime._starting is False
        assert runtime.status()["health"] == "ready"
    finally:
        await runtime.close()


@pytest.mark.parametrize(
    ("info", "health"),
    [
        (handshake_info(protocol_version="2.0"), handshake_health()),
        (handshake_info(protocol_version=1), handshake_health()),
        (handshake_info(pi_agent_core_version="1.7.0"), handshake_health()),
        (handshake_info(pi_ai_version="1.7.0"), handshake_health()),
        (handshake_info(versions_match_pin=False), handshake_health()),
        (
            {key: value for key, value in handshake_info().items() if key != "pi_ai_version"},
            handshake_health(),
        ),
        (
            handshake_info(
                capabilities={
                    "model_rpc": "model.complete",
                    "tool_rpc": "tool.execute",
                    "cancel": False,
                }
            ),
            handshake_health(),
        ),
        (
            handshake_info(capabilities={"model_rpc": "model.complete", "cancel": True}),
            handshake_health(),
        ),
        (handshake_info(), handshake_health(status="degraded")),
        (handshake_info(), handshake_health(initialized=False)),
        (handshake_info(), handshake_health(shutting_down=True)),
        (handshake_info(), {"status": "ok", "initialized": True}),
        (handshake_info(), {"status": "ok", "shutting_down": False}),
    ],
)
async def test_validate_rejects_incomplete_or_incompatible_handshake(info, health):
    bridge = FakeWorkerBridge(info, health)
    runtime = fake_runtime(bridge)
    try:
        with pytest.raises(PiUnavailable):
            await runtime.validate()
        assert runtime._starting is False
        status = runtime.status()
        assert status["initialized"] is False
        assert status["health"] != "ready"
    finally:
        await runtime.close()


async def test_health_exception_clears_starting_flag():
    bridge = FakeWorkerBridge()
    bridge.health_error = RuntimeError("synthetic health failure")
    runtime = fake_runtime(bridge)
    try:
        with pytest.raises(RuntimeError, match="synthetic health failure"):
            await runtime.validate()
        assert runtime._starting is False
        assert runtime.status()["initialized"] is False
        assert runtime.status()["health"] != "ready"
    finally:
        await runtime.close()


async def test_worker_crash_during_task_does_not_auto_restart():
    runtime = PiRuntime(settings())
    try:
        await runtime.validate()
        first = runtime.status()
        model_started = asyncio.Event()

        async def model(messages, tools, max_tokens):
            model_started.set()
            await asyncio.Event().wait()

        async def tool(name, arguments):
            return {"content": "", "is_error": False}

        task = asyncio.create_task(
            runtime.plan(
                run_id="crash-during-task",
                messages=[
                    {"role": "system", "content": "test"},
                    {"role": "user", "content": "hello"},
                ],
                tools=[],
                model_complete=model,
                tool_execute=tool,
                max_model_calls=1,
                max_tool_calls=1,
                max_tokens=16,
            )
        )
        await asyncio.wait_for(model_started.wait(), timeout=5)
        os.kill(first["pid"], signal.SIGKILL)
        outcome = await task
        assert outcome.status != "completed"
        await wait_until(lambda: runtime.bridge is not None and not runtime.bridge.running)
        await asyncio.sleep(0.1)
        status = runtime.status()
        assert status["running"] is False
        assert status["initialized"] is False
        assert status["pid"] is None
        assert status["restarts"] == first["restarts"]
        assert runtime.bridge is not None
        assert runtime.bridge.running is False

        # Only a new valid task may restart the crashed Worker.
        result = await run_fake_plan(runtime, "after-crash-run")
        assert result.status == "completed"
        status = runtime.status()
        assert status["running"] is True
        assert status["initialized"] is True
        assert status["pid"] != first["pid"]
        assert status["worker_generation"] > first["worker_generation"]
    finally:
        await runtime.close()


async def _pi_suppression_harness(tool_sequence):
    """Build a minimal AgentRuntime.pi_plan harness that replays tool_sequence."""
    from types import SimpleNamespace

    from bigfatfish.agent.pi_runtime import PiRunResult
    from bigfatfish.agent.runtime import AgentRuntime, EvidenceContext
    from bigfatfish.agent.tools import CalcArgs, Context, Registry, Result, Tool, calculate
    from bigfatfish.budget import ModelSnapshot
    from bigfatfish.model import Completion, ModelRates
    from bigfatfish.settings import Settings

    agent = object.__new__(AgentRuntime)
    agent.settings = Settings(
        _env_file=None, agent_model_loops=3, agent_tool_calls=6, agent_timeout=10
    )
    provider_model = SimpleNamespace(
        name="test-model", capabilities=SimpleNamespace(function_calling=True)
    )
    agent.budget = SimpleNamespace(
        model=provider_model,
        snapshot=lambda: ModelSnapshot(provider_model, ModelRates(1, 1)),
    )

    async def fake_model(user, messages, authorized, revision, **options):
        return Completion("", 10, 2, (), model_version="test-model", finish_reason="tool_calls")

    agent.model_request = fake_model
    executions = []

    class FakePi:
        available = True

        async def plan(self, **kwargs):
            for name, arguments in tool_sequence:
                result = await kwargs["tool_execute"](name, arguments)
                assert result["is_error"] is False
            return PiRunResult(
                status="completed",
                stop_reason="stop",
                model_calls=1,
                tool_calls=len(tool_sequence),
            )

    agent.pi_runtime = FakePi()
    registry = Registry(
        Tool(
            "calculator",
            "math",
            CalcArgs,
            lambda args: __import__("asyncio").sleep(0, Result(str(calculate(args)))),
            "numeric",
        )
    )
    evidence = EvidenceContext()
    ctx = Context("user", "persona", "request", frozenset({"calculator"}), "Asia/Shanghai", 6)

    async def invoke(name, raw):
        executions.append(raw)
        return Result("4", structure={"value": 4}) if "3+3" not in raw else Result("6")

    async def authorized():
        return True

    return agent, evidence, ctx, registry, invoke, authorized, executions


async def test_pi_plan_suppresses_identical_successful_calls_in_one_run():
    seq = [("calculator", {"expression": "2+2"})] * 2
    agent, evidence, ctx, registry, invoke, authorized, executions = await _pi_suppression_harness(
        seq
    )
    target = __import__("types").SimpleNamespace(kind="calculation_plan", raw="2+2")
    outcome = await agent.pi_plan(
        "user", target, ctx, registry, evidence, invoke, authorized, 1, {"calculator"}
    )
    assert outcome.tool_calls == 2
    assert executions == ['{"expression": "2+2"}']
    assert evidence.tool_duplicate_suppressed == 1


async def test_pi_plan_allows_different_args_and_does_not_cache_errors():
    from types import SimpleNamespace

    seq = [
        ("calculator", {"expression": "2+2"}),
        ("calculator", {"expression": "3+3"}),
        ("calculator", {"expression": "2+2"}),
    ]
    agent, evidence, ctx, registry, invoke, authorized, executions = await _pi_suppression_harness(
        seq
    )
    target = SimpleNamespace(kind="calculation_plan", raw="2+2")
    await agent.pi_plan(
        "user", target, ctx, registry, evidence, invoke, authorized, 1, {"calculator"}
    )
    assert len(executions) == 2  # 2+2 once, 3+3 once, repeat suppressed
    assert evidence.tool_duplicate_suppressed == 1

    calls = []

    async def failing_invoke(name, raw):
        calls.append(raw)
        if len(calls) == 1:
            return __import__("bigfatfish.agent.tools", fromlist=["Result"]).Result(error="timeout")
        return __import__("bigfatfish.agent.tools", fromlist=["Result"]).Result("4")

    class ErrorPi:
        available = True

        async def plan(self, **kwargs):
            first = await kwargs["tool_execute"]("calculator", {"expression": "2+2"})
            assert first["is_error"] is True
            second = await kwargs["tool_execute"]("calculator", {"expression": "2+2"})
            assert second["is_error"] is False
            return __import__("bigfatfish.agent.pi_runtime", fromlist=["PiRunResult"]).PiRunResult(
                status="completed", stop_reason="stop", model_calls=1, tool_calls=2
            )

    evidence2 = type(evidence)()
    ctx2 = type(ctx)("user", "persona", "request", frozenset({"calculator"}), "Asia/Shanghai", 6)
    agent.pi_runtime = ErrorPi()
    await agent.pi_plan(
        "user",
        target,
        ctx2,
        registry,
        evidence2,
        failing_invoke,
        authorized,
        1,
        {"calculator"},
    )
    # The first call failed, so the identical retry must execute again.
    assert len(calls) == 2
    assert evidence2.tool_duplicate_suppressed == 0


async def test_pi_tool_suppression_cache_is_per_run():
    seq = [("calculator", {"expression": "2+2"})] * 2
    agent, evidence, ctx, registry, invoke, authorized, executions = await _pi_suppression_harness(
        seq
    )
    target = __import__("types").SimpleNamespace(kind="calculation_plan", raw="2+2")
    await agent.pi_plan(
        "user", target, ctx, registry, evidence, invoke, authorized, 1, {"calculator"}
    )
    await agent.pi_plan(
        "user", target, ctx, registry, evidence, invoke, authorized, 1, {"calculator"}
    )
    # One execution for the first run (second request suppressed), one for the
    # fresh second run: the cache never leaks across runs.
    assert len(executions) == 2
    assert evidence.tool_duplicate_suppressed == 2


async def test_pi_plan_coalesces_concurrent_identical_tool_calls():
    import asyncio
    from types import SimpleNamespace

    from bigfatfish.agent.pi_runtime import PiRunResult

    seq = [("calculator", {"expression": "2+2"})]
    agent, evidence, ctx, registry, invoke, authorized, executions = await _pi_suppression_harness(
        seq
    )

    async def slow_invoke(name, raw):
        await asyncio.sleep(0.02)
        return await invoke(name, raw)

    class ConcurrentPi:
        available = True

        async def plan(self, **kwargs):
            first, second = await asyncio.gather(
                kwargs["tool_execute"]("calculator", {"expression": "2+2"}),
                kwargs["tool_execute"]("calculator", {"expression": "2+2"}),
            )
            assert first["is_error"] is False and second["is_error"] is False
            return PiRunResult(status="completed", stop_reason="stop", model_calls=1, tool_calls=2)

    agent.pi_runtime = ConcurrentPi()
    target = SimpleNamespace(kind="calculation_plan", raw="2+2")
    await agent.pi_plan(
        "user", target, ctx, registry, evidence, slow_invoke, authorized, 1, {"calculator"}
    )
    assert len(executions) == 1
    assert evidence.tool_duplicate_suppressed == 1
