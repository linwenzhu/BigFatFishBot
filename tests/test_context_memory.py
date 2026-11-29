import sqlite3
from contextlib import closing

from test_bot import Harness
from test_persona_database import LEGACY

from bigfatfish.persona.memory import MemoryBook
from bigfatfish.store import Store


async def test_memory_migration_marks_legacy_and_keeps_scope(tmp_path):
    path = tmp_path / "fixture.sqlite3"
    with closing(sqlite3.connect(path)) as conn:
        conn.executescript(LEGACY)
    async with Store.open(path) as store:
        book = MemoryBook(store)
        items = await book.rows("a", "default")
        assert {item.kind for item in items} == {"legacy"}
        assert {item.provenance for item in items} == {"legacy_summary"}
        assert not await book.rows("b", "default")
        assert not await book.rows("a", "second-role")
    assert len(list((tmp_path / "backups").glob("pre-persona-*.sqlite3"))) == 1


async def test_memory_commands_scope_conflict_correction_and_forget(tmp_path):
    async with Store.open(tmp_path / "fixture.sqlite3") as store:
        app = Harness(store, persona_test_mode=True)
        user = await app.approve_and_consent("alpha")
        other = await app.approve_and_consent("beta")
        assert "已记住" in await app.send("alpha", "/remember 代号=石花钥匙")
        assert "已存在" in await app.send("alpha", "/remember 代号=石花钥匙")
        assert "内容不同" in await app.send("alpha", "/remember 代号=晴窗")
        (saved,) = await app.bot.memories.rows(user, "default")
        assert "已固定" in await app.send("alpha", f"/memory pin {saved.id}")
        assert "没有" in await app.send("beta", f"/memory delete {saved.id}")
        assert not await app.bot.memories.rows(other, "default")
        assert "不符合" in await app.send("alpha", "/remember 验证码=验证码1234")
        await store.save_turn(user, "我的代号", "石花钥匙")
        assert "已更正" in await app.send("alpha", f"/memory correct {saved.id} 晴窗")
        assert not await store.history(user, 10)
        (fixed,) = await app.bot.memories.rows(user, "default")
        assert fixed.pinned and fixed.content == "晴窗"
        await app.send("alpha", "/persona test-story")
        assert "暂无" in await app.send("alpha", "/memories")
        await app.send("alpha", "/forget")
        assert "存储同意" in await app.send("alpha", "/remember 星糖")
        assert not await app.bot.memories.rows(user, "default")
        assert await store.user(user) == ("allowed", False)
        assert "已记录同意" in await app.send("alpha", "/consent")
        assert "暂无" in await app.send("alpha", "/memories")


async def test_layered_context_recall_and_card_profile_ablation(tmp_path):
    async with Store.open(tmp_path / "db") as store:
        app = Harness(store, persona_test_mode=True)
        first = await app.approve_and_consent("alpha")
        await app.approve_and_consent("beta")
        await app.send("alpha", "/remember 代号=石花钥匙")
        await app.send("beta", "/remember 代号=晴窗")
        text = "你还知道我的暗号吗"
        await app.send("alpha", text)
        context = str(app.model.calls[-1])
        assert "石花钥匙" in context and "晴窗" not in context
        role, _ = await app.bot.personas.resolve(first)
        await app.bot.chat(first, text, persona=role.model_copy(update={"context_profile": "card"}))
        assert "石花钥匙" not in str(app.model.calls[-1])


async def test_reflections_verify_scope_and_cannot_revive_deleted_data(tmp_path):
    from bigfatfish.persona.memory import Batch, Candidate, Evidence

    async with Store.open(tmp_path / "record") as store:
        app = Harness(store)
        actor = await app.approve_and_consent("actor")
        peer = await app.approve_and_consent("peer")
        await store.save_turn(actor, "我在准备虚构展览。", "明白")
        await store.save_turn(actor, "这周要整理虚构展品。", "好的")
        await store.save_turn(peer, "别人的私有原句。", "知道了")
        first, second = await store.history(actor, 10)
        (foreign,) = await store.history(peer, 10)
        good = Candidate(
            content="看起来在认真准备活动",
            sources=[
                Evidence(turn=first[0], quote="准备虚构展览"),
                Evidence(turn=second[0], quote="整理虚构展品"),
            ],
        )
        bad = Candidate(
            content="别人的私有原句", sources=[Evidence(turn=foreign[0], quote="别人的私有原句")]
        )
        book = app.bot.memories
        original_segment = [first, second]
        assert await book.archive(
            actor, "default", 1, original_segment, Batch(events=[bad], reflections=[good])
        )
        stored = await book.rows(actor, "default")
        (reflection,) = [item for item in stored if item.kind == "reflection"]
        assert reflection.provenance == "model_inference"
        assert all("别人的" not in item.content for item in stored)
        revoked = await book.change(actor, "default", 1, "delete", reflection.id)
        assert "已删除" in revoked
        assert not await book.archive(
            actor, "default", 1, original_segment, Batch(reflections=[good])
        )
        assert not await book.rows(actor, "default")
        assert await store.history(peer, 10) == [foreign]
