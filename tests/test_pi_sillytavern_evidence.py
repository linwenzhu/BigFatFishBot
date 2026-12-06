"""S215: real Pi Worker evidence must reach the real SillyTavern Native prompt.

The browser-backed ``SillyTavernRuntime`` is replaced by ``NativePromptFixture``
(the D15 pattern), but everything else is the production path: ``Bot.chat``
builds the ``ConversationContext``, ``AgentRuntime`` drives the real Node Pi
Worker, the Worker executes the real calculator/datetime tools, and
``SillyTavernEngine`` turns the captured context into the prompt sent through
the existing ``TurnBudget``.  The second test covers the existing Legacy
fallback selected when Native reports itself unusable.
"""

import json
import re
import shutil
from datetime import datetime, timedelta
from pathlib import Path
from zoneinfo import ZoneInfo

import pytest
from test_agent_tools import approved

from bigfatfish.bot import Bot
from bigfatfish.conversation import EngineManager, LegacyEngine
from bigfatfish.conversation_budget import PromptUse, used_history
from bigfatfish.conversation_context import ConversationContext
from bigfatfish.model import Completion, ToolCall
from bigfatfish.providers.config import Capabilities
from bigfatfish.settings import Settings
from bigfatfish.sillytavern import (
    SillyTavernEngine,
    _bundle,
    _world,
    finalize_native,
)
from bigfatfish.store import Store
from bigfatfish.temporal import HEADER as TEMPORAL_HEADER

SCRIPT = Path(__file__).resolve().parents[1] / "runtimes/pi/src/main.ts"
pytestmark = pytest.mark.skipif(
    not SCRIPT.is_file() or not shutil.which("node"), reason="Pi worker/Node not installed"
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


class NativePromptFixture:
    """Deterministic stand-in for the browser Prompt Manager, same contract as prepare."""

    def __init__(self):
        self.requests = []
        self.returned = []

    async def prepare(self, request, structured):
        assert isinstance(request.context, ConversationContext)
        assert request.engine == "sillytavern"
        self.requests.append((request, structured))
        card, note, packet, limit = _bundle(request, structured)
        world = _world(request) if request.context.world_info else {"entries": {}}
        world_text = "\n".join(row["content"] for row in world["entries"].values())
        system = "\n".join(
            filter(
                None,
                (
                    card["system_prompt"],
                    card["description"],
                    card["personality"],
                    card["scenario"],
                    card["post_history_instructions"],
                    card["mes_example"],
                    world_text,
                    packet.text,
                    note,
                ),
            )
        )
        messages = [{"role": "system", "content": system}]
        for _, question, reply in request.context.history:
            messages.append({"role": "user", "content": question})
            messages.append({"role": "assistant", "content": reply})
        messages.append({"role": "user", "content": request.text})
        used = used_history(request.context, messages, structured)
        messages, used = finalize_native(
            messages, used, request.context, request, limit, structured
        )
        self.returned.append(messages)
        return messages, PromptUse(packet.memory, used, packet.tool_expiry)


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
        pi_worker_script=SCRIPT,
        agent_tools_enabled=True,
        agent_model_loops=3,
        agent_tool_calls=4,
        agent_timeout=20,
        agent_turn_total_requests=8,
        conversation_turn_tokens=1_000_000,
        conversation_turn_cost_micros=1_000_000,
    )


async def bot_for(tmp_path, db, model, fixture, *, native_usable):
    settings = settings_for(tmp_path)
    await approved(db, USER)
    await db.grant_persona(USER, PERSONA_ID, True)
    await db.select_persona(USER, PERSONA_ID)
    engines = EngineManager(
        {PERSONA_ID: "sillytavern"},
        factories={"sillytavern": lambda *_: SillyTavernEngine(fixture)},
        native_status=lambda: {"usable": native_usable},
    )
    return Bot(settings, db, model, engines=engines), engines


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


def evidence_rows_in(text):
    rows = [line.strip() for line in text.splitlines() if line.startswith(EVIDENCE_PREFIX)]
    return rows, evidence_entries(rows)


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


def assert_no_protocol_leak(text, run_ids):
    assert len(run_ids) == 1
    for forbidden in (
        run_ids[0],
        "run_id",
        "jsonrpc",
        "model.complete",
        "tool.execute",
        "toolCallId",
        "tool_call_id",
        "tool_execution_start",
        "agent_start",
    ):
        assert forbidden not in text, forbidden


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
    assert arguments == {"calculator": {"expression": EXPRESSION}, "datetime": {"action": "now"}}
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


async def test_pi_evidence_enters_native_sillytavern_prompt_exactly_once(tmp_path):
    model = SyntheticPiModel()
    fixture = NativePromptFixture()
    async with Store.open(":memory:") as db:
        bot, engines = await bot_for(tmp_path, db, model, fixture, native_usable=True)
        assert bot.agent.runtime_mode == "pi"
        assert engines.selection(PERSONA_ID)["effective"] == "sillytavern"
        run_ids = []
        original = bot.agent.pi_runtime.plan

        async def record_plan(**options):
            run_ids.append(options["run_id"])
            return await original(**options)

        bot.agent.pi_runtime.plan = record_plan
        before = datetime.now(ZoneInfo("Asia/Shanghai"))
        try:
            reply = await bot.chat(USER, TEXT)
            runtime_status = bot.agent.pi_runtime.status()
            instances = dict(engines.instances)
            prepared = fixture.returned
            final_messages = model.calls[-1][0]
        finally:
            after = datetime.now(ZoneInfo("Asia/Shanghai"))
            await bot.agent.close()
            await engines.close()

        assert reply == f"合成最终回复：成本差额为 {CALC_VALUE}。"
        assert runtime_status["running"] is True and runtime_status["pid"]
        assert engines.versions[PERSONA_ID]["engine"] == "sillytavern"
        assert engines.versions[PERSONA_ID]["runtime"] == SillyTavernEngine.engine_version
        assert isinstance(
            instances[("sillytavern", PERSONA_ID, PERSONA_VERSION)], SillyTavernEngine
        )

        # The real Bot/Agent built this ConversationContext and handed it to the engine.
        assert len(fixture.requests) == 1
        assert len(prepared) == 1
        assert final_messages == prepared[0]
        request, structured = fixture.requests[0]
        assert structured is False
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

        # The one planning call and the one final reply each pass the existing budget.
        assert await db._rows("SELECT sum(requests) FROM model_daily WHERE scope='global'") == [
            (3,)
        ]
        assert await db._rows(
            "SELECT tool, calls, failed FROM tool_daily WHERE scope='global' ORDER BY tool"
        ) == [("calculator", 1, 0), ("datetime", 1, 0)]


async def test_pi_evidence_enters_legacy_fallback_once_without_replanning(tmp_path):
    model = SyntheticPiModel()
    fixture = NativePromptFixture()
    async with Store.open(":memory:") as db:
        bot, engines = await bot_for(tmp_path, db, model, fixture, native_usable=False)
        selection = engines.selection(PERSONA_ID)
        assert selection["requested"] == "sillytavern"
        assert selection["effective"] == "legacy"
        run_ids = []
        original = bot.agent.pi_runtime.plan

        async def record_plan(**options):
            run_ids.append(options["run_id"])
            return await original(**options)

        bot.agent.pi_runtime.plan = record_plan
        before = datetime.now(ZoneInfo("Asia/Shanghai"))
        try:
            reply = await bot.chat(USER, TEXT)
            runtime_status = bot.agent.pi_runtime.status()
            instances = dict(engines.instances)
        finally:
            after = datetime.now(ZoneInfo("Asia/Shanghai"))
            await bot.agent.close()
            await engines.close()

        assert reply == f"合成最终回复：成本差额为 {CALC_VALUE}。"
        assert runtime_status["running"] is True and runtime_status["pid"]
        assert engines.versions[PERSONA_ID]["engine"] == "legacy"
        assert engines.versions[PERSONA_ID]["runtime"] == LegacyEngine.engine_version
        assert isinstance(instances[("legacy", PERSONA_ID, PERSONA_VERSION)], LegacyEngine)
        # Native was never entered; the same Pi evidence reaches the Legacy prompt.
        assert fixture.requests == []

        text = final_prompt(model)
        rows, entries = evidence_rows_in(text)
        value = assert_tools_once(entries, text)
        assert before - timedelta(seconds=1) <= value <= after + timedelta(seconds=1)
        assert len(rows) == 2
        assert_retained(text)
        assert_no_protocol_leak(text, run_ids)
        assert_single_planning(model, bot)
        assert await db._rows("SELECT sum(requests) FROM model_daily WHERE scope='global'") == [
            (3,)
        ]
        assert await db._rows(
            "SELECT tool, calls, failed FROM tool_daily WHERE scope='global' ORDER BY tool"
        ) == [("calculator", 1, 0), ("datetime", 1, 0)]
