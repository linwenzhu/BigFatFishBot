import asyncio
import sqlite3
from contextlib import closing

import pytest

from bigfatfish.budget import BudgetExceeded, ModelBudget, conservative_input
from bigfatfish.model import Completion, ModelUnavailable
from bigfatfish.settings import Settings
from bigfatfish.store import Store

MESSAGES = [{"role": "user", "content": "测试"}]


class Gate:
    name = "test"

    def __init__(self):
        self.calls = 0
        self.entered = asyncio.Event()
        self.release = asyncio.Event()

    async def complete(self, messages, *, max_tokens):
        self.calls += 1
        self.entered.set()
        await self.release.wait()
        return Completion("有效回复", 14, 5)


async def test_atomic_reservation_across_users_and_settlement(tmp_path):
    model = Gate()
    settings = Settings(_env_file=None, global_daily_requests=2, user_daily_requests=1)
    async with Store.open(tmp_path / "db") as store:
        guard = ModelBudget(store, model, settings)
        first = asyncio.create_task(guard.complete("a", MESSAGES, max_tokens=50))
        async with asyncio.timeout(2):
            await model.entered.wait()
            with pytest.raises(BudgetExceeded):
                await guard.complete("a", MESSAGES, max_tokens=50)
            second = asyncio.create_task(guard.complete("b", MESSAGES, max_tokens=50))
            while model.calls < 2:
                await asyncio.sleep(0)
            with pytest.raises(BudgetExceeded):
                await guard.complete("c", MESSAGES, max_tokens=50)
            model.release.set()
            await asyncio.gather(first, second)
        assert await store._rows(
            "SELECT requests,tokens FROM model_daily WHERE scope='global'"
        ) == [(2, 38)]
        await store.register("a")
        await store.reset("a", forget=True)
        assert not await store._rows("SELECT scope FROM model_daily WHERE scope='user:a'")
        with pytest.raises(BudgetExceeded):
            await guard.complete("a", MESSAGES, max_tokens=50)


async def test_fee_guard_and_failure_hold_reservation_across_restart(tmp_path):
    settings = Settings(
        _env_file=None,
        global_daily_cost_micros=conservative_input(MESSAGES) + 48,
        input_price_micros_per_million=1_000_000,
        output_price_micros_per_million=1_000_000,
    )

    class Failed:
        name = "test"

        async def complete(self, messages, *, max_tokens):
            raise ModelUnavailable("network")

    path = tmp_path / "db"
    async with Store.open(path) as store:
        cap = ModelBudget(store, Failed(), settings)
        with pytest.raises(BudgetExceeded):
            await cap.complete("a", MESSAGES, max_tokens=50)
        with pytest.raises(ModelUnavailable):
            await cap.complete("a", MESSAGES, max_tokens=45)
    async with Store.open(path) as store:
        with pytest.raises(BudgetExceeded):
            await ModelBudget(store, Failed(), settings).complete("b", MESSAGES, max_tokens=5)


async def test_phase_1_database_upgrades_with_legacy_snapshot(tmp_path):
    path = tmp_path / "db"
    async with Store.open(path) as store:
        await store.register("a")
        await store.save_turn("a", "迁移前", "旧对话")
    with closing(sqlite3.connect(path)) as original:
        original.executescript(
            "DROP TABLE model_daily; DROP TABLE memory_items; DROP TABLE narrative_state; PRAGMA user_version=1;"
        )
    async with Store.open(path) as store:
        assert await store.history("a", 1) == [(1, "迁移前", "旧对话")]
        assert await store._rows("PRAGMA user_version") == [(11,)]
        assert await store._rows("SELECT * FROM model_daily") == []
    (backup,) = (tmp_path / "backups").glob("*.sqlite3")
    with closing(sqlite3.connect(backup)) as original:
        assert original.execute("PRAGMA user_version").fetchone() == (1,)
