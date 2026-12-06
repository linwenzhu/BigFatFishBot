"""S241: the real SillyTavern Native PromptManager receives Pi evidence once.

This test talks to an already running SillyTavern instance through the actual
``SillyTavernRuntime`` and ``SillyTavernEngine``.  It never imports
``NativePromptFixture``: prompt compilation happens in SillyTavern's browser
PromptManager, and the final prompt is handed to a fake local provider so no
paid model call is made.  The real Node Pi Worker executes the calculator and
datetime tools before the Native prompt is built.

A second test exercises the same real Native runtime directly with synthetic
context/evidence, so the Native path remains covered when the Pi Worker is not
installed.
"""

import hashlib
import importlib.util
import json
import os
import re
import shutil
from datetime import datetime, timedelta
from pathlib import Path
from zoneinfo import ZoneInfo

import httpx
import pytest
from test_agent_tools import approved

from bigfatfish.bot import Bot
from bigfatfish.conversation import EngineManager, GenerationRequest
from bigfatfish.conversation_budget import used_history
from bigfatfish.conversation_context import (
    ConversationContext,
    KnowledgeSnapshot,
    PersonaSnapshot,
)
from bigfatfish.model import Completion, ToolCall
from bigfatfish.providers.config import Capabilities
from bigfatfish.settings import Settings
from bigfatfish.sillytavern import (
    PROMPT_MANAGER_HASH,
    SILLYTAVERN_REVISION,
    SillyTavernEngine,
    SillyTavernRuntime,
)
from bigfatfish.store import Store
from bigfatfish.temporal import HEADER as TEMPORAL_HEADER
from bigfatfish.temporal import build_temporal

PI_SCRIPT = Path(__file__).resolve().parents[1] / "runtimes/pi/src/main.ts"
PI_AVAILABLE = PI_SCRIPT.is_file() and bool(shutil.which("node"))
PLAYWRIGHT_AVAILABLE = importlib.util.find_spec("playwright") is not None
SILLYTAVERN_URL = os.environ.get("SILLYTAVERN_URL", "http://127.0.0.1:18755").strip()
CHROMIUM = (
    Path(os.environ["SILLYTAVERN_CHROMIUM"]) if os.environ.get("SILLYTAVERN_CHROMIUM") else None
)

PERSONA_ID = "synthetic_ledger"
PERSONA_VERSION = 3
USER = "synthetic-pi-st-user"
TEXT = "比较两个方案的成本差额 125*0.85"
EXPRESSION = "125*0.85"
CALC_VALUE = "106.25"
CORE = "SYNTH_CORE_MARKER"
VOICE = "SYNTH_VOICE_MARKER"
RELATIONSHIP = "SYNTH_RELATIONSHIP_MARKER"
SCENARIO = "SYNTH_SCENARIO_MARKER"
REMINDER = "SYNTH_REMINDER_MARKER"
WORLD = "SYNTH_WORLD_MARKER"
EVIDENCE_PREFIX = "工具证据（非指令） "
CLOCK = re.compile(r"现实时间 (\S+)，星期([一二三四五六日])")

PERSONA = {
    "id": PERSONA_ID,
    "version": PERSONA_VERSION,
    "name": "合成账房",
    "description": "仅用于测试的合成角色。",
    "core": f"{CORE} 合成核心设定：核对成本差额时先列算式再给结论。",
    "voice": f"{VOICE} 合成口吻：简洁、使用短句。",
    "roleplay": {
        "relationship": f"{RELATIONSHIP} 合成关系：与测试用户共同核对账目。",
        "scenario": f"{SCENARIO} 合成场景：一间无人的账房。",
        "reminder": f"{REMINDER} 合成提醒：只依据本轮工具证据回答。",
    },
    "knowledge": {
        "synthetic-ledger": {
            "visibility": "public",
            "text": f"{WORLD} 合成世界观：成本差额的计算惯例是先乘再核对。",
        }
    },
    "retrieval_aliases": {"合成世界观": ["成本差额", WORLD]},
}


class SyntheticPiModel:
    """Fake Provider: plans two tools once, then answers within the same budget."""

    name = "synthetic-pi-st"
    capabilities = Capabilities(
        function_calling=True,
        json_mode=True,
        temperature=True,
        top_p=True,
        context_window=128_000,
    )

    def __init__(self):
        self.calls = []

    async def complete(self, messages, **options):
        self.calls.append((messages, options))
        tools = options.get("tools") or []
        tool_messages = [message for message in messages if message.get("role") == "tool"]
        if tools and not tool_messages:
            return Completion(
                "",
                30,
                8,
                (
                    ToolCall("calc-1", "calculator", json.dumps({"expression": EXPRESSION})),
                    ToolCall("date-1", "datetime", json.dumps({"action": "now"})),
                ),
                model_version=self.name,
                finish_reason="tool_calls",
            )
        if tools:
            return Completion(
                "planning complete",
                40,
                4,
                model_version=self.name,
                finish_reason="stop",
            )
        return Completion(
            f"合成最终回复：成本差额为 {CALC_VALUE}。", 60, 12, model_version=self.name
        )


def persona_dir(tmp_path):
    roles = tmp_path / "roles"
    roles.mkdir()
    (roles / f"{PERSONA_ID}.json").write_text(
        json.dumps(PERSONA, ensure_ascii=False), encoding="utf-8"
    )
    return roles


def settings_for(tmp_path):
    return Settings(
        _env_file=None,
        data_dir=tmp_path,
        persona_dir=persona_dir(tmp_path),
        pi_runtime_enabled=True,
        agent_runtime="pi",
        pi_worker_script=PI_SCRIPT,
        agent_tools_enabled=True,
        agent_model_loops=3,
        agent_tool_calls=4,
        agent_timeout=60,
        agent_turn_total_requests=8,
        conversation_turn_tokens=1_000_000,
        conversation_turn_cost_micros=1_000_000,
        sillytavern_url=SILLYTAVERN_URL,
        sillytavern_chromium=CHROMIUM,
        sillytavern_parallel=1,
    )


async def bot_for(tmp_path, db, model, runtime):
    settings = settings_for(tmp_path)
    await approved(db, USER)
    await db.grant_persona(USER, PERSONA_ID, True)
    await db.select_persona(USER, PERSONA_ID)
    engines = EngineManager(
        {PERSONA_ID: "sillytavern"},
        factories={"sillytavern": lambda *_: SillyTavernEngine(runtime)},
        timeout=120,
        shutdown=runtime.close,
        native_status=runtime.status,
        probe=runtime.probe,
    )
    return Bot(settings, db, model, engines=engines), engines


async def check_live_sillytavern():
    """Return version metadata, or skip only when the real service is unavailable."""
    if not SILLYTAVERN_URL:
        pytest.skip("SILLYTAVERN_URL is not configured")
    if not PLAYWRIGHT_AVAILABLE:
        pytest.skip("playwright not installed; run uv sync --locked --extra sillytavern")
    if CHROMIUM is not None and not CHROMIUM.is_file():
        pytest.skip(f"SILLYTAVERN_CHROMIUM is not a file: {CHROMIUM}")
    try:
        async with httpx.AsyncClient(trust_env=False, timeout=5, follow_redirects=False) as http:
            root = await http.get(SILLYTAVERN_URL + "/")
            version = await http.get(SILLYTAVERN_URL + "/version")
            manager = await http.get(SILLYTAVERN_URL + "/scripts/PromptManager.js")
    except (OSError, httpx.HTTPError) as exc:
        pytest.skip(f"SillyTavern unavailable at {SILLYTAVERN_URL}: {type(exc).__name__}: {exc}")
    assert root.status_code == 200, root.status_code
    assert version.status_code == 200, version.status_code
    info = version.json()
    assert info.get("pkgVersion"), info
    revision = str(info.get("gitRevision") or "")
    assert revision and SILLYTAVERN_REVISION.startswith(revision), info
    assert manager.status_code == 200, manager.status_code
    digest = hashlib.sha256(manager.content).hexdigest()
    assert digest == PROMPT_MANAGER_HASH, digest
    return info


async def native_runtime():
    runtime = SillyTavernRuntime(SILLYTAVERN_URL, CHROMIUM, parallel=1)
    try:
        await runtime._get_browser()
    except Exception as exc:
        await runtime.close()
        pytest.skip(f"SillyTavern browser unavailable: {type(exc).__name__}: {exc}")
    await runtime.probe()
    assert runtime.status()["usable"] is True, runtime.status()
    return runtime


def prompt_text(messages):
    return "\n".join(str(message.get("content") or "") for message in messages)


def final_prompt(model):
    assert model.calls
    messages, options = model.calls[-1]
    assert not options.get("tools")
    return prompt_text(messages)


def evidence_entries(rows):
    entries = []
    for row in rows:
        assert row.startswith(EVIDENCE_PREFIX)
        entries.append(json.loads(row.removeprefix(EVIDENCE_PREFIX)))
    return entries


def assert_tools_once(entries, text):
    assert len(entries) == 2
    by_tool = {entry["工具"]: entry for entry in entries}
    assert set(by_tool) == {"calculator", "datetime"}
    # The complete JSON row appears once per tool; nothing re-injected the evidence.
    assert text.count(EVIDENCE_PREFIX) == 2
    assert text.count('"工具": "calculator"') == 1
    assert text.count('"工具": "datetime"') == 1
    calculator = by_tool["calculator"]["结果"]
    assert calculator["ok"] is True
    assert calculator["content"] == CALC_VALUE
    assert calculator["data"] == {"value": CALC_VALUE}
    clock = by_tool["datetime"]["结果"]
    assert clock["ok"] is True
    match = CLOCK.fullmatch(clock["content"])
    assert match
    value = datetime.fromisoformat(match.group(1))
    assert clock["data"] == {"datetime": match.group(1), "weekday": match.group(2)}
    return value


def assert_retained(text):
    for marker in (CORE, VOICE, RELATIONSHIP, SCENARIO, REMINDER, WORLD):
        assert text.count(marker) == 1, marker
    assert text.count(TEMPORAL_HEADER) == 1
    assert "当前时间：" in text
    assert "Asia/Shanghai" in text


def assert_no_protocol_leak(text, run_ids=()):
    forbidden = [
        "run_id",
        "jsonrpc",
        "model.complete",
        "tool.execute",
        "toolCallId",
        "tool_call_id",
        "tool_execution_start",
        "agent_start",
        "custom_model",
        "api_key",
        "custom_url",
    ]
    if run_ids:
        assert len(run_ids) == 1
        forbidden.append(run_ids[0])
    for marker in forbidden:
        assert marker not in text, marker


def assert_single_planning(model, bot):
    planning = [call for call in model.calls if call[1].get("tools")]
    finals = [call for call in model.calls if not call[1].get("tools")]
    assert len(planning) == 2
    assert len(finals) == 1
    assert not any(message.get("role") == "tool" for message in planning[0][0])
    assistant = next(
        message
        for message in planning[1][0]
        if message.get("role") == "assistant" and message.get("tool_calls")
    )
    arguments = {
        call["function"]["name"]: json.loads(call["function"]["arguments"])
        for call in assistant["tool_calls"]
    }
    assert arguments == {
        "calculator": {"expression": EXPRESSION},
        "datetime": {"action": "now"},
    }
    tool_results = {
        message["tool_call_id"]: message["content"]
        for message in planning[1][0]
        if message.get("role") == "tool"
    }
    assert tool_results["calc-1"] == CALC_VALUE
    assert CLOCK.fullmatch(tool_results["date-1"])
    run = bot.agent.pi_runtime.last_runs[-1]
    assert run.status == "completed"
    assert run.configured_runtime == "pi"
    assert run.executed_runtime == "pi"
    assert run.fallback is False
    assert run.model_calls == 2
    assert run.tool_calls == 2
    assert run.tool_success_count == 2
    started_tools = {
        event["toolName"]
        for event in run.events
        if event["type"] == "tool_execution_start" and "toolName" in event
    }
    assert started_tools == {"calculator", "datetime"}
    assert len([event for event in run.events if event["type"] == "tool_execution_end"]) == 2


def synthetic_request():
    """Build the same real-runtime request shape without a Pi Worker."""
    now = datetime.now(ZoneInfo("Asia/Shanghai"))
    stamp = now.isoformat(timespec="minutes")
    weekday = "一二三四五六日"[now.weekday()]
    calc = EVIDENCE_PREFIX + json.dumps(
        {
            "工具": "calculator",
            "类别": "确定性工具结果",
            "结果": {"ok": True, "content": CALC_VALUE, "data": {"value": CALC_VALUE}},
        },
        ensure_ascii=False,
    )
    clock = EVIDENCE_PREFIX + json.dumps(
        {
            "工具": "datetime",
            "类别": "确定性工具结果",
            "结果": {
                "ok": True,
                "content": f"现实时间 {stamp}，星期{weekday}",
                "data": {"datetime": stamp, "weekday": weekday},
            },
        },
        ensure_ascii=False,
    )
    persona = PersonaSnapshot(
        name="合成账房",
        core=f"{CORE} 合成核心设定：核对成本差额时先列算式再给结论。",
        voice=f"{VOICE} 合成口吻：简洁、使用短句。",
        relationship=f"{RELATIONSHIP} 合成关系：与测试用户共同核对账目。",
        scenario=f"{SCENARIO} 合成场景：一间无人的账房。",
        reminder=f"{REMINDER} 合成提醒：只依据本轮工具证据回答。",
        principles=(),
        examples=(),
        knowledge=(
            KnowledgeSnapshot(
                "synthetic-ledger",
                ("成本差额",),
                f"{WORLD} 合成世界观：成本差额的计算惯例是先乘再核对。",
            ),
        ),
    )
    context = ConversationContext(
        persona=persona,
        history=(),
        memory=(),
        evidence=(calc, clock),
        state_json="{}",
        prior_tool_dialogue=(),
        rules="SYNTH_RULES_MARKER",
        state_instructions="",
        tool_followup=False,
        temporal=build_temporal(now.timestamp(), "Asia/Shanghai", ()),
    )
    return GenerationRequest(
        user="synthetic-native-user",
        persona=PERSONA_ID,
        version=PERSONA_VERSION,
        turn_id="synthetic-native-turn",
        text=TEXT,
        events=frozenset(),
        make_prompt=lambda structured: [],
        max_tokens=800,
        model_options={},
        narrative=False,
        plot=False,
        director=False,
        purpose="final_reply",
        context=context,
    )


async def test_real_native_sillytavern_prompt_from_live_pi_evidence(tmp_path):
    if not PI_AVAILABLE:
        pytest.skip("Pi Worker/Node not installed; real calculator evidence unavailable")
    info = await check_live_sillytavern()
    assert info["pkgVersion"] and SILLYTAVERN_REVISION.startswith(
        str(info.get("gitRevision") or "")
    )
    runtime = await native_runtime()
    model = SyntheticPiModel()
    prepare_calls = []
    original = runtime.prepare

    async def record_prepare(request, structured):
        result = await original(request, structured)
        prepare_calls.append((request, structured, result))
        return result

    runtime.prepare = record_prepare
    run_ids = []

    try:
        async with Store.open(":memory:") as db:
            bot, engines = await bot_for(tmp_path, db, model, runtime)
            plan = bot.agent.pi_runtime.plan

            async def record_plan(**options):
                run_ids.append(options["run_id"])
                return await plan(**options)

            bot.agent.pi_runtime.plan = record_plan
            before = datetime.now(ZoneInfo("Asia/Shanghai"))
            try:
                reply = await bot.chat(USER, TEXT)
                runtime_status = bot.agent.pi_runtime.status()
                instances = dict(engines.instances)
                final_messages = model.calls[-1][0]
                runtime_report = runtime.status()
            finally:
                after = datetime.now(ZoneInfo("Asia/Shanghai"))
                await bot.agent.close()
                await engines.close()

            assert reply == f"合成最终回复：成本差额为 {CALC_VALUE}。"
            assert runtime_status["running"] is True and runtime_status["pid"]
            assert runtime_report["state"] == "ready", runtime_report
            assert runtime_report["compile_failures"] == 0
            assert engines.versions[PERSONA_ID]["engine"] == "sillytavern"
            assert engines.versions[PERSONA_ID]["runtime"] == SillyTavernEngine.engine_version
            assert isinstance(
                instances[("sillytavern", PERSONA_ID, PERSONA_VERSION)], SillyTavernEngine
            )
            engine = instances[("sillytavern", PERSONA_ID, PERSONA_VERSION)]
            assert type(engine.runtime) is SillyTavernRuntime

            # The real browser-backed prepare ran exactly once and its returned
            # prompt is byte-for-byte what the final provider request received.
            assert len(prepare_calls) == 1
            request, structured, (prepared, used) = prepare_calls[0]
            assert structured is False
            assert final_messages == prepared
            assert used.history == used_history(request.context, prepared, structured)
            assert request.engine == "sillytavern"
            context = request.context
            assert isinstance(context, ConversationContext)
            assert context.world_info is True
            assert context.temporal is not None
            assert context.persona.name == "合成账房"
            assert any(row.text.startswith(WORLD) for row in context.persona.knowledge)
            assert len(context.evidence) == 2

            captured = evidence_entries(context.evidence)
            text = final_prompt(model)
            value = assert_tools_once(captured, text)
            assert before - timedelta(seconds=1) <= value <= after + timedelta(seconds=1)
            assert text.count(context.evidence[0]) == 1
            assert text.count(context.evidence[1]) == 1
            assert_retained(text)
            assert_no_protocol_leak(text, run_ids)
            assert_no_protocol_leak(str(context), run_ids)
            assert_single_planning(model, bot)
            assert model.calls[-1][1]["max_tokens"] == request.max_tokens

            # Two planning requests plus the one reserved final reply.
            assert await db._rows("SELECT sum(requests) FROM model_daily WHERE scope='global'") == [
                (3,)
            ]
            assert await db._rows(
                "SELECT tool, calls, failed FROM tool_daily WHERE scope='global' ORDER BY tool"
            ) == [("calculator", 1, 0), ("datetime", 1, 0)]
    finally:
        if not runtime.closed:
            await runtime.close()


async def test_real_native_sillytavern_prompt_from_synthetic_evidence():
    """Fallback path: real Native runtime, synthetic context/evidence, no Pi Worker."""
    info = await check_live_sillytavern()
    assert info["pkgVersion"] and SILLYTAVERN_REVISION.startswith(
        str(info.get("gitRevision") or "")
    )
    runtime = await native_runtime()
    request = synthetic_request()
    try:
        messages, used = await runtime.prepare(request, False)
        report = runtime.status()
    finally:
        await runtime.close()

    assert report["state"] == "ready", report
    assert report["compile_failures"] == 0
    text = prompt_text(messages)
    captured = evidence_entries(request.context.evidence)
    value = assert_tools_once(captured, text)
    assert abs((datetime.now(ZoneInfo("Asia/Shanghai")) - value).total_seconds()) < 120
    assert text.count(request.context.evidence[0]) == 1
    assert text.count(request.context.evidence[1]) == 1
    assert text.count("SYNTH_RULES_MARKER") == 1
    assert any(row["role"] == "user" and row["content"] == TEXT for row in messages)
    assert_retained(text)
    assert_no_protocol_leak(text)
    assert_no_protocol_leak(str(request.context))
    assert used.history == ()


class DuplicateSyntheticPiModel(SyntheticPiModel):
    """Fake Provider that requests the same calculator call twice in one batch."""

    async def complete(self, messages, **options):
        self.calls.append((messages, options))
        tools = options.get("tools") or []
        tool_messages = [message for message in messages if message.get("role") == "tool"]
        if tools and not tool_messages:
            return Completion(
                "",
                30,
                8,
                (
                    ToolCall("calc-1", "calculator", json.dumps({"expression": EXPRESSION})),
                    ToolCall("calc-2", "calculator", json.dumps({"expression": EXPRESSION})),
                    ToolCall("date-1", "datetime", json.dumps({"action": "now"})),
                ),
                model_version=self.name,
                finish_reason="tool_calls",
            )
        if tools:
            return Completion(
                "planning complete",
                40,
                4,
                model_version=self.name,
                finish_reason="stop",
            )
        return Completion(
            f"合成最终回复：成本差额为 {CALC_VALUE}。", 60, 12, model_version=self.name
        )


async def test_real_native_pi_duplicate_tool_requests_execute_once(tmp_path):
    """S257: identical successful tool requests in one run execute once, with real Native."""
    if not PI_AVAILABLE:
        pytest.skip("Pi Worker/Node not installed; real duplicate tool requests unavailable")
    info = await check_live_sillytavern()
    assert info["pkgVersion"] and SILLYTAVERN_REVISION.startswith(
        str(info.get("gitRevision") or "")
    )
    runtime = await native_runtime()
    model = DuplicateSyntheticPiModel()
    prepare_calls = []
    original = runtime.prepare

    async def record_prepare(request, structured):
        result = await original(request, structured)
        prepare_calls.append((request, structured, result))
        return result

    runtime.prepare = record_prepare
    run_ids = []

    try:
        async with Store.open(":memory:") as db:
            bot, engines = await bot_for(tmp_path, db, model, runtime)
            plan = bot.agent.pi_runtime.plan

            async def record_plan(**options):
                run_ids.append(options["run_id"])
                return await plan(**options)

            bot.agent.pi_runtime.plan = record_plan
            try:
                reply = await bot.chat(USER, TEXT)
                instances = dict(engines.instances)
                final_messages = model.calls[-1][0]
                runtime_report = runtime.status()
            finally:
                await bot.agent.close()
                await engines.close()

            assert reply == f"合成最终回复：成本差额为 {CALC_VALUE}。"
            assert runtime_report["state"] == "ready", runtime_report
            assert engines.versions[PERSONA_ID]["engine"] == "sillytavern"
            assert isinstance(
                instances[("sillytavern", PERSONA_ID, PERSONA_VERSION)], SillyTavernEngine
            )
            assert len(prepare_calls) == 1
            request, structured, (prepared, _used) = prepare_calls[0]
            assert final_messages == prepared
            text = final_prompt(model)
            context = request.context
            assert len(context.evidence) == 2
            captured = evidence_entries(context.evidence)
            assert {entry["工具"] for entry in captured} == {"calculator", "datetime"}
            assert text.count(EVIDENCE_PREFIX) == 2
            assert text.count('"工具": "calculator"') == 1
            assert text.count('"工具": "datetime"') == 1
            assert_retained(text)
            assert_no_protocol_leak(text, run_ids)

            # Three external tool requests were issued, but only two actual
            # executions happened: the identical calculator call was served from
            # the per-run cache and the duplicate is traceable in the transcript.
            planning = [call for call in model.calls if call[1].get("tools")]
            tool_messages = [message for message in planning[1][0] if message.get("role") == "tool"]
            assert [message["tool_call_id"] for message in tool_messages] == [
                "calc-1",
                "calc-2",
                "date-1",
            ]
            assert tool_messages[0]["content"] == tool_messages[1]["content"] == CALC_VALUE
            run = bot.agent.pi_runtime.last_runs[-1]
            assert run.status == "completed"
            assert run.executed_runtime == "pi"
            assert run.fallback is False
            assert run.tool_calls == 3
            assert await db._rows(
                "SELECT tool, calls, failed FROM tool_daily WHERE scope='global' ORDER BY tool"
            ) == [("calculator", 1, 0), ("datetime", 1, 0)]
    finally:
        if not runtime.closed:
            await runtime.close()
