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


class BlockingPiModel(PiFlowModel):
    def __init__(self):
        super().__init__()
        self.started = asyncio.Event()
        self.release = asyncio.Event()

    async def complete(self, messages, **options):
        self.calls.append((messages, options))
        if options.get("tools"):
            self.started.set()
            await self.release.wait()
            return Completion(
                "",
                10,
                2,
                (ToolCall("blocked-1", "calculator", '{"expression":"1+1"}'),),
                model_version="pi-flow-test",
                finish_reason="tool_calls",
            )
        return Completion("normal", 10, 2, model_version="pi-flow-test")


async def test_consent_withdrawal_cancels_agent_before_final_reply(tmp_path):
    from test_agent_tools import approved

    from bigfatfish.bot import Bot

    settings = Settings(
        _env_file=None,
        pi_runtime_enabled=True,
        agent_runtime="pi",
        agent_tools_enabled=True,
        pi_worker_script=SCRIPT,
        agent_timeout=10,
        agent_turn_total_requests=8,
        conversation_turn_tokens=1_000_000,
        conversation_turn_cost_micros=1_000_000,
    )
    async with Store.open(":memory:") as db:
        await approved(db, "a", "b")
        model = BlockingPiModel()
        bot = Bot(settings, db, model)
        try:
            task = asyncio.create_task(bot.chat("a", "比较两个方案的成本差额 125*0.85"))
            await asyncio.wait_for(model.started.wait(), 5)
            await db.set_state("a", "blocked")
            reply = await asyncio.wait_for(task, 5)
            assert reply == ""
            assert len(model.calls) == 1
            b_reply = await bot.chat("b", "你好")
            assert b_reply
        finally:
            model.release.set()
            await bot.agent.close()


class SequentialPiModel:
    name = "sequential-pi-test"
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
                10,
                2,
                (ToolCall("calc-seq", "calculator", '{"expression":"125*0.85"}'),),
                model_version="sequential-pi-test",
                finish_reason="tool_calls",
            )
        if tools and len(tool_messages) == 1:
            return Completion(
                "",
                10,
                2,
                (ToolCall("date-seq", "datetime", '{"action":"now"}'),),
                model_version="sequential-pi-test",
                finish_reason="tool_calls",
            )
        if tools:
            return Completion(
                "planning finished",
                10,
                2,
                model_version="sequential-pi-test",
                finish_reason="stop",
            )
        return Completion("结论：106.25。", 10, 2, model_version="sequential-pi-test")


async def _submit_and_receipt(
    tmp_path,
    model,
    *,
    key,
    text,
    loops=3,
    token_limit=None,
    cost_limit=None,
    require_reply=True,
):
    from test_d13_unified_fastapi import KEY, TOKENS, client, create_app, setup_core
    from test_unified_core_v2 import BOT, provision

    from bigfatfish.store import Store

    base = provision(tmp_path)
    settings = base.model_copy(
        update={
            "pi_runtime_enabled": True,
            "agent_runtime": "pi",
            "agent_tools_enabled": True,
            "pi_worker_script": SCRIPT,
            "agent_timeout": 15,
            "agent_model_loops": loops,
            "agent_tool_calls": 5,
            **({"conversation_turn_tokens": token_limit} if token_limit is not None else {}),
            **({"conversation_turn_cost_micros": cost_limit} if cost_limit is not None else {}),
        }
    )
    qq_cm = Store.open(tmp_path / "qq.sqlite3")
    wx_cm = Store.open(tmp_path / "wx.sqlite3")
    qq = await qq_cm.__aenter__()
    wx = await wx_cm.__aenter__()
    directory = await setup_core(settings, qq, wx, model)
    app = create_app(directory, TOKENS, admin_key=KEY)
    from test_d13_unified_fastapi import allow
    from test_unified_core_v2 import actor

    user = actor("qq", BOT, 60001)
    await allow(qq, user)
    async with client(app, "qq") as q:
        payload = {
            "account": str(BOT),
            "sender": str(60001),
            "message_id": key,
            "text": text,
        }
        submitted = await q.post("/v2/messages", json=payload)
        assert submitted.status_code == 202
        task_id = submitted.json()["id"]
        task = None
        for _ in range(150):
            task = (await q.get(f"/v2/tasks/{task_id}")).json()
            if task["reply_ready"] or task["state"] == "failed":
                break
            await asyncio.sleep(0.03)
        assert task
        if not require_reply:
            return directory, qq, wx, qq_cm, wx_cm, task
        reply = await q.post(f"/v2/tasks/{task_id}/reply")
        assert reply.status_code == 200
        receipt = await q.post(
            f"/v2/tasks/{task_id}/receipt",
            json={"reply_id": reply.json()["id"], "outcome": "accepted"},
        )
        assert receipt.status_code == 204
    return directory, qq, wx, qq_cm, wx_cm


async def test_default_budget_http_sequential_tools_and_final_reserve(tmp_path):
    model = SequentialPiModel()
    directory, qq, wx, qq_cm, wx_cm = await _submit_and_receipt(
        tmp_path,
        model,
        key="default-budget-seq",
        text="比较两个方案的成本差额 125*0.85",
    )
    try:
        assert directory.services["qq"].bot.agent.runtime_mode == "pi"
        assert len(model.calls) == 4  # planning 1, planning 2, planning 3, final reply
        tool_calls = [call for call in model.calls if call[1].get("tools")]
        assert len(tool_calls) == 3
        all_messages = str(model.calls)
        assert "125*0.85" in all_messages
        assert "datetime" in all_messages
        final_prompt = str(model.calls[-1][0])
        assert "工具证据" in final_prompt
        assert "106.25" in final_prompt
        assert (await qq._rows("SELECT count(*) FROM inbound_tasks")) == [(1,)]
        assert (await qq._rows("SELECT sum(requests) FROM model_daily WHERE scope='global'"))[0][
            0
        ] == 4
    finally:
        await directory.close()
        await qq_cm.__aexit__(None, None, None)
        await wx_cm.__aexit__(None, None, None)


class GreedyPiModel(SequentialPiModel):
    async def complete(self, messages, **options):
        self.calls.append((messages, options))
        tools = options.get("tools") or []
        if tools:
            return Completion(
                "",
                10,
                2,
                (ToolCall(f"greedy-calc-{len(self.calls)}", "calculator", '{"expression":"2+2"}'),),
                model_version="sequential-pi-test",
                finish_reason="tool_calls",
            )
        return Completion("预算内的最终回复。", 10, 2, model_version="sequential-pi-test")


async def test_default_budget_http_exhaustion_preserves_final_reply(tmp_path):
    model = GreedyPiModel()
    directory, qq, wx, qq_cm, wx_cm = await _submit_and_receipt(
        tmp_path,
        model,
        key="default-budget-greedy",
        text="比较两个方案的成本差额 125*0.85",
        loops=5,
    )
    try:
        assert directory.services["qq"].bot.agent.runtime_mode == "pi"
        assert len(model.calls) == 4
        assert len([call for call in model.calls if call[1].get("tools")]) == 3
        assert "预算内" in str(model.calls[-1][0]) or not model.calls[-1][1].get("tools")
        assert (await qq._rows("SELECT sum(requests) FROM model_daily WHERE scope='global'"))[0][
            0
        ] == 4
    finally:
        await directory.close()
        await qq_cm.__aexit__(None, None, None)
        await wx_cm.__aexit__(None, None, None)


class MarkerModel(PiFlowModel):
    def __init__(self, marker):
        super().__init__()
        self.marker = marker

    async def complete(self, messages, **options):
        self.calls.append((messages, options))
        tools = options.get("tools") or []
        if tools and not any(message.get("role") == "tool" for message in messages):
            return Completion(
                "",
                10,
                2,
                (ToolCall(f"{self.marker}-calc", "calculator", '{"expression":"6*7"}'),),
                model_version=self.marker,
                finish_reason="tool_calls",
            )
        if tools:
            return Completion("planning", 10, 2, model_version=self.marker, finish_reason="stop")
        return Completion(f"{self.marker} final", 10, 2, model_version=self.marker)


async def test_dual_channel_pi_workers_are_isolated(tmp_path):
    async with Store.open(tmp_path / "qq.sqlite3") as qq, Store.open(tmp_path / "wx.sqlite3") as wx:
        from test_agent_tools import approved

        await approved(qq, "qq-user")
        await approved(wx, "wx-user")
        settings = Settings(
            _env_file=None,
            pi_runtime_enabled=True,
            agent_runtime="pi",
            agent_tools_enabled=True,
            pi_worker_script=SCRIPT,
            agent_timeout=15,
            agent_model_loops=3,
            agent_tool_calls=4,
            agent_turn_total_requests=8,
            conversation_turn_tokens=1_000_000,
            conversation_turn_cost_micros=1_000_000,
        )
        qq_model, wx_model = MarkerModel("qq-marker"), MarkerModel("wx-marker")
        qq_bot, wx_bot = Bot(settings, qq, qq_model), Bot(settings, wx, wx_model)
        try:
            await qq_bot.memories.remember("qq-user", "default", 1, "qq-private-marker")
            await wx_bot.memories.remember("wx-user", "default", 1, "wx-private-marker")
            await asyncio.gather(
                qq_bot.chat("qq-user", "比较两个方案的成本差额 6*7"),
                wx_bot.chat("wx-user", "比较两个方案的成本差额 6*7"),
            )
            qq_pid = qq_bot.agent.pi_runtime.status()["pid"]
            wx_pid = wx_bot.agent.pi_runtime.status()["pid"]
            assert qq_pid and wx_pid and qq_pid != wx_pid
            qq_prompts = str(qq_model.calls)
            wx_prompts = str(wx_model.calls)
            assert "wx-marker" not in qq_prompts
            assert "qq-marker" not in wx_prompts
            assert "wx-private-marker" not in qq_prompts
            assert "qq-private-marker" not in wx_prompts
            assert "6*7" in qq_prompts and "6*7" in wx_prompts
            assert len(await qq.history("qq-user", 10)) == 1
            assert len(await wx.history("wx-user", 10)) == 1
            assert await wx.history("qq-user", 10) == []

            import os
            import signal

            os.kill(qq_pid, signal.SIGKILL)
            await asyncio.sleep(0.3)
            assert wx_bot.agent.pi_runtime.status()["pid"] == wx_pid
            assert wx_bot.agent.pi_runtime.status()["running"] is True
            assert qq_bot.agent.pi_runtime.status()["running"] is False
            await qq_bot.agent.pi_runtime.validate()
            assert qq_bot.agent.pi_runtime.status()["initialized_pid"] != qq_pid
            assert wx_bot.agent.pi_runtime.status()["pid"] == wx_pid
        finally:
            await qq_bot.agent.close()
            await wx_bot.agent.close()


class TwoRoundBlockingPiModel(SequentialPiModel):
    def __init__(self):
        super().__init__()
        self.first = asyncio.Event()
        self.second = asyncio.Event()
        self.release = asyncio.Event()

    async def complete(self, messages, **options):
        self.calls.append((messages, options))
        tools = options.get("tools") or []
        tool_messages = [message for message in messages if message.get("role") == "tool"]
        if tools and not tool_messages:
            self.first.set()
            return Completion(
                "",
                10,
                2,
                (ToolCall("two-calc", "calculator", '{"expression":"8*8"}'),),
                model_version="sequential-pi-test",
                finish_reason="tool_calls",
            )
        if tools and len(tool_messages) == 1:
            self.second.set()
            await self.release.wait()
            return Completion(
                "",
                10,
                2,
                (ToolCall("two-date", "datetime", '{"action":"now"}'),),
                model_version="sequential-pi-test",
                finish_reason="tool_calls",
            )
        if tools:
            return Completion("planning", 10, 2, model_version="sequential-pi-test")
        return Completion("should not be sent", 10, 2, model_version="sequential-pi-test")


async def test_consent_withdrawal_between_planning_rounds_stops_second_tool(tmp_path):
    from test_agent_tools import approved

    from bigfatfish.bot import Bot

    settings = Settings(
        _env_file=None,
        pi_runtime_enabled=True,
        agent_runtime="pi",
        agent_tools_enabled=True,
        pi_worker_script=SCRIPT,
        agent_timeout=10,
        agent_model_loops=3,
        agent_tool_calls=4,
        agent_turn_total_requests=8,
        conversation_turn_tokens=1_000_000,
        conversation_turn_cost_micros=1_000_000,
    )
    async with Store.open(":memory:") as db:
        await approved(db, "a")
        model = TwoRoundBlockingPiModel()
        bot = Bot(settings, db, model)
        try:
            task = asyncio.create_task(bot.chat("a", "比较两个方案的成本差额 8*8"))
            await asyncio.wait_for(model.first.wait(), 5)
            await asyncio.wait_for(model.second.wait(), 5)
            await db.set_state("a", "blocked")
            reply = await asyncio.wait_for(task, 5)
            assert reply == ""
            assert len(model.calls) == 2
            assert not model.release.is_set()
        finally:
            model.release.set()
            await bot.agent.close()


async def test_consent_withdrawal_cancels_running_tool(tmp_path, monkeypatch):
    from test_agent_tools import approved

    from bigfatfish.agent import runtime as runtime_module
    from bigfatfish.bot import Bot

    started = asyncio.Event()

    async def blocked_tool(args):
        started.set()
        await asyncio.Future()

    monkeypatch.setattr(runtime_module, "calculate", blocked_tool)
    settings = Settings(
        _env_file=None,
        pi_runtime_enabled=True,
        agent_runtime="pi",
        agent_tools_enabled=True,
        pi_worker_script=SCRIPT,
        agent_timeout=10,
        agent_model_loops=3,
        agent_tool_calls=4,
        agent_turn_total_requests=8,
        conversation_turn_tokens=1_000_000,
        conversation_turn_cost_micros=1_000_000,
    )
    async with Store.open(":memory:") as db:
        await approved(db, "a")
        model = PiFlowModel()
        bot = Bot(settings, db, model)
        try:
            task = asyncio.create_task(bot.chat("a", "比较两个方案的成本差额 125*0.85"))
            await asyncio.wait_for(started.wait(), 5)
            await db.set_state("a", "blocked")
            reply = await asyncio.wait_for(task, 5)
            assert reply == ""
            assert len(model.calls) == 1
            assert await db.history("a", 10) == []
        finally:
            await bot.agent.close()


async def test_cancelling_one_channel_does_not_stop_the_other(tmp_path):
    from test_agent_tools import approved

    from bigfatfish.bot import Bot

    settings = Settings(
        _env_file=None,
        pi_runtime_enabled=True,
        agent_runtime="pi",
        agent_tools_enabled=True,
        pi_worker_script=SCRIPT,
        agent_timeout=15,
        agent_model_loops=3,
        agent_tool_calls=4,
        agent_turn_total_requests=8,
        conversation_turn_tokens=1_000_000,
        conversation_turn_cost_micros=1_000_000,
    )
    async with Store.open(tmp_path / "qq.sqlite3") as qq, Store.open(tmp_path / "wx.sqlite3") as wx:
        await approved(qq, "qq-user")
        await approved(wx, "wx-user")
        qq_model = BlockingPiModel()
        wx_model = MarkerModel("wx-marker")
        qq_bot, wx_bot = Bot(settings, qq, qq_model), Bot(settings, wx, wx_model)
        try:
            task = asyncio.create_task(qq_bot.chat("qq-user", "比较两个方案的成本差额 125*0.85"))
            await asyncio.wait_for(qq_model.started.wait(), 5)
            qq_pid = qq_bot.agent.pi_runtime.status()["pid"]
            task.cancel()
            with pytest.raises(asyncio.CancelledError):
                await task
            wx_reply = await wx_bot.chat("wx-user", "比较两个方案的成本差额 6*7")
            assert wx_reply
            assert wx_bot.agent.pi_runtime.status()["running"] is True
            assert wx_bot.agent.pi_runtime.status()["pid"] != qq_pid
        finally:
            qq_model.release.set()
            await qq_bot.agent.close()
            await wx_bot.agent.close()
