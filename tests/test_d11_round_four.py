import asyncio
import json
from dataclasses import replace
from pathlib import Path
from shutil import copyfile

import pytest
from test_d11_round_three import request
from test_unified_core_v2 import SyntheticModel

from bigfatfish.bot import Bot
from bigfatfish.budget import BudgetExceeded, ModelBudget
from bigfatfish.conversation import EngineManager, EngineProfile, GenerationResult, TurnBudget
from bigfatfish.conversation_context import TurnLimits
from bigfatfish.settings import Settings
from bigfatfish.store import Store
from research.dialogue_quality.aggregate_review import SCHEMA, summarize

ROOT = Path(__file__).resolve().parents[1] / "characters"


def setup_personas(path):
    roles = path / "personas"
    roles.mkdir()
    for key in ("vera/shen_jianwei.json", "taffy/ace_taffy.json"):
        copyfile(ROOT / key, roles / Path(key).name)
    private = path / "plots"
    private.mkdir(mode=0o700)
    config = private / "shen_jianwei.json"
    config.write_text(
        json.dumps(
            {
                "persona": "shen_jianwei",
                "clues": {"dummy": {"text": "合成剧情线索"}},
                "secrets": {"probe": {"fact": "剧情隐私标记·只在合成用例", "requires": ["dummy"]}},
            },
            ensure_ascii=False,
        )
    )
    config.chmod(0o600)
    return {"persona_dir": roles, "plot_dir": private}


async def authorize(store, name, role):
    await store.register(name)
    await store.set_state(name, "allowed")
    await store.consent(name)
    await store.grant_persona(name, role, True)
    await store.select_persona(name, role)


async def test_turn_budget_reserves_across_parallel_calls():
    settings = Settings(
        _env_file=None,
        input_price_micros_per_million=300000,
        output_price_micros_per_million=1200000,
    )
    msg = [{"role": "user", "content": "示例"}]
    async with Store.open(":memory:") as store:
        budget = ModelBudget(store, SyntheticModel(), settings)
        bounded = TurnBudget(
            budget, replace(request("a", "vera", "x"), limits=TurnLimits(1, 200, 500))
        )
        outcomes = await asyncio.gather(
            *(bounded.complete("a", msg, max_tokens=50) for _ in range(3)),
            return_exceptions=True,
        )
        assert sum(isinstance(error, BudgetExceeded) for error in outcomes) == 2
        assert bounded.requests == 1
        for cap in (TurnLimits(2, 100, 500), TurnLimits(2, 1000, 1)):
            limited = TurnBudget(budget, replace(request("a", "vera", "x"), limits=cap))
            with pytest.raises(BudgetExceeded):
                await limited.complete("a", msg, max_tokens=50)
            assert limited.requests == 0


class Capture:
    def __init__(self, delay=False):
        self.delay = delay
        self.started = asyncio.Event()
        self.cancelled = asyncio.Event()
        self.closed = False
        self.requests = []

    async def generate(self, got, budget):
        self.requests.append(got)
        self.started.set()
        if self.delay:
            try:
                await asyncio.Future()
            finally:
                self.cancelled.set()
        model = await budget.complete(
            got.user, [{"role": "user", "content": got.text}], max_tokens=64
        )
        return GenerationResult(model)

    async def close(self):
        self.closed = True


@pytest.mark.parametrize("revocation", ["forget", "block", "grant", "pilot", "selection"])
async def test_bot_cancels_actual_generation_after_revoke(tmp_path, revocation):
    role = "ace_taffy"
    engine = Capture(delay=True)
    manager = EngineManager({}, factories={"candidate": lambda *_: engine})
    async with Store.open(":memory:") as store:
        await authorize(store, "author", role)
        profile = EngineProfile(engine="candidate", pilot_only=True)
        await store.set_conversation_profile(role, profile.model_dump_json())
        await store.set_conversation_pilot("author", role, True)
        bot = Bot(
            Settings(_env_file=None, **setup_personas(tmp_path)),
            store,
            SyntheticModel(),
            engines=manager,
        )
        task = asyncio.create_task(bot.chat("author", "权限取消测试"))
        await asyncio.wait_for(engine.started.wait(), 3)
        if revocation == "forget":
            await store.reset("author", forget=True)
        elif revocation == "block":
            await store.set_state("author", "blocked")
        elif revocation == "grant":
            await store.grant_persona("author", role, False)
        elif revocation == "pilot":
            await store.set_conversation_pilot("author", role, False)
        else:
            await store.select_persona("author", "default")
        assert await asyncio.wait_for(task, 2) == ""
        assert engine.cancelled.is_set()
        assert not await store.history("author", 3, persona_id=role)


async def test_profiles_restart_scope_and_idle_reap(tmp_path):
    settings = Settings(_env_file=None, **setup_personas(tmp_path))
    path = tmp_path / "test.sqlite3"
    pera, perb = "shen_jianwei", "ace_taffy"
    async with Store.open(path) as store:
        await authorize(store, "a", pera)
        await authorize(store, "b", perb)
        for role in (pera, perb):
            config = EngineProfile(engine="candidate", temperature=0.6, prompt="合成指导")
            await store.set_conversation_profile(role, config.model_dump_json())
        await store.grant_persona("a", perb, True)
    instances = {pera: Capture(), perb: Capture()}
    manager = EngineManager(
        {}, factories={"candidate": lambda role, _: instances[role]}, idle_seconds=0
    )
    async with Store.open(path) as store:
        bot = Bot(settings, store, SyntheticModel(), engines=manager)
        await bot.memories.remember("a", pera, 6, "独立甲记忆", pinned=True)
        await asyncio.gather(bot.chat("a", "独立甲"), bot.chat("b", "独立乙"))
        (a,) = instances[pera].requests
        (b,) = instances[perb].requests
        assert a.context is not None and b.context is not None
        assert a.context.persona.name != b.context.persona.name
        assert "独立甲记忆" in str(a.context.memory) and "独立甲记忆" not in str(b.context.memory)
        assert a.context.prompt == b.context.prompt == "合成指导"
        assert a.model_options["temperature"] == b.model_options["temperature"] == 0.6
        await store.select_persona("a", perb)
        await bot.chat("a", "改用塔菲")
        assert instances[perb].requests[-1].user == "a"
        assert "独立甲记忆" not in str(instances[perb].requests[-1].context.memory)
        await store.select_persona("a", "default")
        assert "默认助手冒烟" in await bot.chat("a", "默认助手冒烟")
        await manager.reap()
        assert instances[pera].closed and instances[perb].closed
        await manager.close()
        with pytest.raises(asyncio.CancelledError):
            await manager.generate(request("a", pera, "已关闭"), bot.budget)
    async with Store.open(path) as reopened:
        assert json.loads(await reopened.conversation_profile(pera))["engine"] == "candidate"
        assert await reopened._rows("PRAGMA integrity_check") == [("ok",)]
        assert await reopened._rows("PRAGMA foreign_key_check") == []


def test_composite_uses_zero_and_never_counts_blank_severity_as_no():
    mapping = {}
    ratings = {}
    for case, pair in enumerate(((0, 4), (2, 2), (None, 3))):
        for engine, score in zip(("legacy", "sillytavern"), pair, strict=True):
            code = f"{case}/{engine}"
            mapping[code] = {
                "cohort": "H",
                "case": str(case),
                "role": "taffy",
                "engine": engine,
                "valid": True,
            }
            ratings[code] = {"score": score, "severe": "是" if code == "0/legacy" else None}
    result = summarize({"schema": SCHEMA, "mapping": mapping}, ratings)["results"]["H"]["taffy"]
    assert result["legacy"]["mean_score"] == 1
    assert result["legacy"]["severe_rate"] == 1 and result["legacy"]["severe_evaluated"] == 1
    assert result["sillytavern"]["severe_rate"] is None
    assert result["pairs"] == 2 and result["wins"] == 1 and result["ties"] == 1


async def test_v10_upgrade_backup_preserves_history_and_legacy_can_resume(tmp_path):
    from contextlib import closing
    from sqlite3 import connect

    live = tmp_path / "rehearsal.sqlite"
    async with Store.open(live) as store:
        await authorize(store, "test-owner", "default")
        assert await store.record_chat(
            "test-owner", "default", 1, "保留这条", "合成回复", ("fake", 2, 3)
        )
    with closing(connect(live)) as old:
        old.execute("DROP TABLE conversation_pilots")
        old.execute("DROP TABLE conversation_profiles")
        old.execute("PRAGMA user_version=10")
        old.commit()
    async with Store.open(live) as latest:
        assert await latest._rows("PRAGMA user_version") == [(11,)]
        assert (await latest.history("test-owner", 1))[-1][1:] == ("保留这条", "合成回复")
        assert await latest._rows("PRAGMA integrity_check") == [("ok",)]
        assert await latest._rows("PRAGMA foreign_key_check") == []
    (backup,) = tuple((tmp_path / "backups").glob("pre-persona-*.sqlite3"))
    with closing(connect(backup)) as fallback:
        assert fallback.execute("PRAGMA user_version").fetchone() == (10,)
        assert fallback.execute("PRAGMA integrity_check").fetchone() == ("ok",)
        assert fallback.execute("SELECT question,answer FROM turns").fetchone() == (
            "保留这条",
            "合成回复",
        )
        assert not fallback.execute(
            "SELECT 1 FROM sqlite_schema WHERE name='conversation_profiles'"
        ).fetchone()
