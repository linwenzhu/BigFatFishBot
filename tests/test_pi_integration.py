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
