import shutil
from pathlib import Path

import pytest
from test_agent_tools import Model, approved

from bigfatfish.bot import Bot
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
