import asyncio
import shutil
from pathlib import Path

import pytest
from test_agent_tools import Model, approved

from bigfatfish.bot import Bot
from bigfatfish.model import Completion, ToolCall
from bigfatfish.providers.config import Capabilities
from bigfatfish.settings import Settings
from bigfatfish.store import Store

SCRIPT = Path(__file__).resolve().parents[1] / "runtimes/pi/src/main.ts"
pytestmark = pytest.mark.skipif(
    not SCRIPT.is_file() or not shutil.which("node"), reason="Pi worker/Node not installed"
)


async def test_pi_runtime_full_bot_path_and_ordinary_chat_stays_legacy():
    settings = Settings(
        _env_file=None,
        pi_runtime_enabled=True,
        pi_worker_script=SCRIPT,
        agent_model_loops=3,
        agent_tool_calls=3,
        agent_timeout=20,
    )
    async with Store.open(":memory:") as db:
        await approved(db, "a")
        model = Model()
        bot = Bot(settings, db, model)
        bot.agent.runtime_mode = "pi"
        try:
            ordinary = await bot.chat("a", "你好")
            assert ordinary
            assert bot.agent.pi_runtime is not None
            assert bot.agent.pi_runtime.status()["running"] is False
            deterministic = await bot.chat("a", "今天星期几")
            assert deterministic
            assert bot.agent.pi_runtime.status()["running"] is False
            reply = await bot.chat("a", "比较两个方案的成本差额 125*0.85")
            assert reply
            assert bot.agent.pi_runtime.status()["running"] is True
        finally:
            await bot.agent.close()


async def test_dual_channel_core_close_stops_both_pi_workers(tmp_path):
    import os

    from test_d13_unified_fastapi import setup_core
    from test_unified_core_v2 import SyntheticModel, provision

    from bigfatfish.store import Store

    base = provision(tmp_path)
    settings = base.model_copy(
        update={"pi_runtime_enabled": True, "pi_worker_script": SCRIPT, "agent_timeout": 10}
    )
    async with Store.open(tmp_path / "qq.sqlite3") as qq, Store.open(tmp_path / "wx.sqlite3") as wx:
        directory = await setup_core(settings, qq, wx, SyntheticModel())
        pids = []
        try:
            for name in ("qq", "ilink"):
                agent = directory.services[name].bot.agent
                await agent.pi_runtime.validate()
                status = agent.pi_runtime.status()
                assert status["running"] is True
                pids.append(status["pid"])
            await directory.close()
            for name in ("qq", "ilink"):
                runtime = directory.services[name].bot.agent.pi_runtime
                status = runtime.status()
                assert status["running"] is False
                assert status["pid"] is None
                assert runtime.bridge is not None
                assert runtime.bridge.status().pending == 0
                assert runtime.bridge._runs == {}
            for pid in pids:
                with pytest.raises(ProcessLookupError):
                    os.kill(pid, 0)
            await directory.close()  # idempotent repeated close
        finally:
            await directory.close()


class PiFlowModel:
    name = "pi-flow-test"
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
                    ToolCall("calc-1", "calculator", '{"expression":"125*0.85"}'),
                    ToolCall("date-1", "datetime", '{"action":"now"}'),
                ),
                model_version="pi-flow-test",
                finish_reason="tool_calls",
            )
        if tools:
            return Completion(
                "planning complete",
                40,
                4,
                model_version="pi-flow-test",
                finish_reason="stop",
            )
        return Completion("答案是 106.25。", 60, 12, model_version="pi-flow-test")


async def test_full_api_message_flow_uses_real_pi_two_tools_and_receipt(tmp_path):
    from test_d13_unified_fastapi import (
        KEY,
        TOKENS,
        allow,
        client,
        create_app,
        setup_core,
    )
    from test_unified_core_v2 import BOT, actor, provision

    from bigfatfish.store import Store

    base = provision(tmp_path)
    settings = base.model_copy(
        update={
            "pi_runtime_enabled": True,
            "agent_runtime": "pi",
            "pi_worker_script": SCRIPT,
            "agent_model_loops": 3,
            "agent_tool_calls": 3,
            "agent_timeout": 15,
            "agent_tools_enabled": True,
            "agent_turn_total_requests": 8,
            "conversation_turn_tokens": 1_000_000,
            "conversation_turn_cost_micros": 1_000_000,
        }
    )
    async with Store.open(tmp_path / "qq.sqlite3") as qq, Store.open(tmp_path / "wx.sqlite3") as wx:
        directory = await setup_core(settings, qq, wx, PiFlowModel())
        app = create_app(directory, TOKENS, admin_key=KEY)
        user = actor("qq", BOT, 60001)
        await allow(qq, user)
        model = directory.services["qq"].bot.model
        async with client(app, "qq") as q:
            payload = {
                "account": str(BOT),
                "sender": str(60001),
                "message_id": "pi-flow-1",
                "text": "比较两个方案的成本差额 125*0.85",
            }
            submitted = await q.post("/v2/messages", json=payload)
            assert submitted.status_code == 202
            task_id = submitted.json()["id"]
            task = None
            for _ in range(100):
                task = (await q.get(f"/v2/tasks/{task_id}")).json()
                if task["reply_ready"]:
                    break
                await asyncio.sleep(0.05)
            assert task and task["reply_ready"] is True
            reply = await q.post(f"/v2/tasks/{task_id}/reply")
            assert reply.status_code == 200
            reply_id = reply.json()["id"]
            receipt = await q.post(
                f"/v2/tasks/{task_id}/receipt",
                json={"reply_id": reply_id, "outcome": "accepted"},
            )
            assert receipt.status_code == 204
            before_duplicate_calls = len(model.calls)
            duplicate = await q.post("/v2/messages", json=payload)
            assert duplicate.status_code in {202, 409}
            await asyncio.sleep(0.1)
            assert len(model.calls) == before_duplicate_calls
            assert (await qq._rows("SELECT count(*) FROM inbound_tasks")) == [(1,)]

        assert directory.services["qq"].bot.agent.runtime_mode == "pi"
        assert directory.services["qq"].bot.agent.pi_runtime.status()["running"] is True
        assert len(model.calls) >= 3  # Pi planning + final reply
        tool_prompts = [str(messages) for messages, options in model.calls if options.get("tools")]
        assert any("calculator" in prompt for prompt in tool_prompts)
        assert any("datetime" in prompt for prompt in tool_prompts)
        final_prompt = str(model.calls[-1][0])
        assert "工具证据" in final_prompt
        assert "106.25" in final_prompt
        assert (await qq._rows("SELECT count(*) FROM inbound_tasks")) == [(1,)]
        assert (await qq._rows("SELECT sum(requests) FROM model_daily WHERE scope='global'"))[0][
            0
        ] >= 3
        await directory.close()
