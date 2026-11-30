import asyncio
import json
import sqlite3
from contextlib import closing

import pytest
from test_bot import Harness
from test_natural_plot import natural_config
from test_persona_database import LEGACY

from bigfatfish.merge import rehearsal
from bigfatfish.model import Completion
from bigfatfish.store import Store


async def test_private_role_grants_expire_without_erasing_data(tmp_path):
    public, directory, _ = natural_config(tmp_path)
    filename = public / "fixture.json"
    role = json.loads(filename.read_text())
    filename.write_text(json.dumps(role | {"visibility": "private"}))
    async with Store.open(":memory:") as store:
        app = Harness(store, persona_dir=public, plot_dir=directory)
        a = await app.approve_and_consent("alpha")
        await app.approve_and_consent("beta")
        assert "fixture" not in await app.send("alpha", "/personas")
        assert "不可用" in await app.send("alpha", "/persona fixture")
        assert "已更新" in await app.send("owner", f"/persona-admin grant fixture {a}")
        assert "fixture" in await app.send("alpha", "/personas")
        assert "fixture" not in await app.send("beta", "/personas")
        await app.send("alpha", "/persona fixture")
        await app.send("alpha", "保留自己的记忆")
        assert "已更新" in await app.send("owner", f"/persona-admin revoke fixture {a}")
        assert "default" in await app.send("alpha", "/persona")
        assert len(await store.history(a, 2, persona_id="fixture")) == 1


async def test_director_same_request_respects_refusal_survives_restart(tmp_path):
    public, directory, _ = natural_config(tmp_path)
    filename = public / "fixture.json"
    role = json.loads(filename.read_text())
    filename.write_text(json.dumps(role | {"story_tracks": {"work": "排练和声"}}))
    database = tmp_path / "case.sqlite"
    async with Store.open(database) as store:
        app = Harness(store, persona_dir=public, plot_dir=directory, experimental_director=True)
        a = await app.approve_and_consent("alpha")
        b = await app.approve_and_consent("beta")
        await app.send("alpha", "/persona fixture")
        await app.send("beta", "/persona fixture")
        calls = []

        async def model(messages, *, max_tokens, json_mode=False):
            calls.append(messages)
            body = {
                "reply": "要不要一起试一遍和声？",
                "intention": {
                    "kind": "活动",
                    "status": "active",
                    "text": "一起试唱和声",
                    "evidence": "一起试一遍和声",
                },
                "story": {
                    "track": "work",
                    "status": "proposed",
                    "text": "一起试唱和声",
                    "evidence": "一起试一遍和声",
                },
            }
            return Completion(json.dumps(body, ensure_ascii=False), 30, 12)

        app.model.complete = model
        assert "一起试一遍" in await app.send("alpha", "有点无聊")
        assert len(calls) == 1
        assert await store._rows("SELECT count(*) FROM director_state WHERE user_id=?", (b,)) == [
            (0,)
        ]

    async with Store.open(database) as store:
        app = Harness(store, persona_dir=public, plot_dir=directory, experimental_director=True)
        app.model.complete = model
        await app.send("alpha", "今天不想参加活动")
        assert "一起试唱和声" in str(calls[-1])
        assert await store._rows("SELECT status FROM director_state WHERE category='story'") == [
            ("abandoned",)
        ]
        assert await store._rows(
            "SELECT count(*) FROM director_sources WHERE category='story'"
        ) == [(2,)]
        await store.reset(a, forget=True)
        assert await store._rows("SELECT * FROM director_state") == []


def test_merge_copies_only_merges_scopes_and_can_be_replayed(tmp_path):
    inputs = tmp_path / "sources"
    inputs.mkdir()
    original, trial = inputs / "original.sqlite", inputs / "trial.sqlite"
    with closing(sqlite3.connect(original)) as db:
        db.executescript(LEGACY)

    async def seed():
        async with Store.open(trial) as db:
            for user in ("a", "c"):
                await db.register(user)
                await db.consent(user)
                await db.set_state(user, "allowed")
            await db.select_persona("a", "fixture")
            await db._write("INSERT INTO quality_permission VALUES ('a',strftime('%s','now'))")
            await db.record_chat(
                "a",
                "fixture",
                2,
                "试运行",
                "私有数据样例",
                ("fixture", 100, 5),
                quality=("试运行", "私有数据样例", "test-config"),
            )
            (event,) = (await db._rows("SELECT event_id FROM quality_turns"))[0]
            await db._write(
                "INSERT INTO quality_feedback VALUES (?,'good',strftime('%s','now'),'')", (event,)
            )

    asyncio.run(seed())
    output = tmp_path / "merge-1"
    first = rehearsal(original, trial, output)
    second = rehearsal(original, trial, tmp_path / "merge-2")
    assert first == second
    assert first["candidate"]["tables"]["turns"] == 3
    assert first["foreign_keys"] == "ok"
    assert first["candidate"]["tables"]["quality_feedback"] == 1
    with pytest.raises(FileExistsError):
        rehearsal(original, trial, output)
    with closing(sqlite3.connect(output / "bot.sqlite3")) as db:
        assert db.execute(
            "SELECT persona_id,count(*) FROM turns GROUP BY persona_id"
        ).fetchall() == [("default", 2), ("fixture", 1)]
        assert db.execute(
            "SELECT requests,input,output FROM usage WHERE user_id='a'"
        ).fetchone() == (3, 110, 25)
    with closing(sqlite3.connect(original)) as db:
        assert db.execute("PRAGMA user_version").fetchone() == (0,)


async def test_user_withdrawal_of_last_claim_does_not_erase_another_actor(tmp_path):
    public, directory, _ = natural_config(tmp_path)
    async with Store.open(":memory:") as store:
        app = Harness(store, persona_dir=public, plot_dir=directory)
        actors = [await app.approve_and_consent(name) for name in ("alpha", "beta")]
        role = app.bot.personas.registry.get("fixture")
        vault = app.bot.plot.load(role)
        for name, actor in zip(("alpha", "beta"), actors, strict=True):
            await app.send(name, "/persona fixture")
            await app.send(name, "我的化名是渡鸦信标。")
            assert (await app.bot.plot.view(actor, role.id, vault))[0] == {"identity"}
        await app.send("alpha", "刚才我说的是开玩笑的。")
        assert not (await app.bot.plot.view(actors[0], role.id, vault))[0]
        assert (await app.bot.plot.view(actors[1], role.id, vault))[0] == {"identity"}


def test_story_cannot_skip_from_proposal_to_completion_or_claim_hidden_material():
    from bigfatfish.persona.config import Persona
    from bigfatfish.persona.director import StoryDirector, StoryProposal

    role = Persona(id="stage", name="测试", story_tracks={"work": "舞台准备"})
    empty = {"intention": {}, "story": {}}
    proposed = StoryProposal(track="work", status="proposed", text="试唱和声", evidence="一起试唱")
    assert (
        StoryDirector.apply(role, empty, None, proposed, "在吗", "要不要一起试唱", lambda _: True)
        == []
    )
    assert StoryDirector.apply(
        role, empty, None, proposed, "在吗", "要不要一起试唱", lambda _: False
    ) == [("story", "work", "proposed", "试唱和声")]
    active = {"intention": {}, "story": {"work": {"状态": "proposed", "内容": "试唱和声"}}}
    complete = StoryProposal(
        track="work", status="completed", text="改写的内容", evidence="我做完了"
    )
    assert (
        StoryDirector.apply(role, active, None, complete, "我做完了", "好", lambda _: False) == []
    )
    agreeing = StoryProposal(track="work", status="ongoing", text="改写的内容", evidence="我同意")
    assert StoryDirector.apply(role, active, None, agreeing, "我同意", "好", lambda _: False) == [
        ("story", "work", "ongoing", "试唱和声")
    ]
    active["story"]["work"]["状态"] = "ongoing"
    assert StoryDirector.apply(role, active, None, complete, "我做完了", "好", lambda _: False) == [
        ("story", "work", "completed", "试唱和声")
    ]
