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


async def test_concurrent_users_keep_same_role_prompts_scoped_and_reopen(tmp_path):
    import asyncio

    from bigfatfish.dispatcher import Dispatcher
    from bigfatfish.model import Completion

    path = tmp_path / "isolated"
    async with Store.open(path) as store:
        app = Harness(store)
        a = await app.approve_and_consent("alpha")
        b = await app.approve_and_consent("beta")
        await app.send("alpha", "/remember 代号=紫粒风图")
        await app.send("beta", "/remember 代号=蓝棉石牌")
        pending = {}
        both_entered = asyncio.Event()

        async def model(messages, *, max_tokens):
            last = messages[-1]["content"]
            pending[last] = str(messages)
            if len(pending) >= 2:
                both_entered.set()
            await both_entered.wait()
            return Completion("正确路由")

        app.model.complete = model
        dispatcher = Dispatcher(app.bot.handle, 8, 0)
        first = await dispatcher.submit(app.msg("alpha", "甲的代号是什么"))
        second = await dispatcher.submit(app.msg("beta", "乙的代号是什么"))
        async with asyncio.timeout(2):
            assert all(await asyncio.gather(first, second))
        await dispatcher.close(1)
        assert (
            "紫粒风图" in pending["甲的代号是什么"] and "蓝棉石牌" not in pending["甲的代号是什么"]
        )
        assert (
            "蓝棉石牌" in pending["乙的代号是什么"] and "紫粒风图" not in pending["乙的代号是什么"]
        )
    async with Store.open(path) as reopened:
        book = MemoryBook(reopened)
        assert (await book.recall(a, "default", "暗号", []))[0].content == "紫粒风图"
        assert (await book.recall(b, "default", "暗号", []))[0].content == "蓝棉石牌"


async def test_input_over_actual_dynamic_context_never_calls_model(tmp_path):
    from bigfatfish.persona.config import Persona

    role = Persona.model_validate(
        {
            "id": "oversized",
            "name": "临时",
            "state_mode": "narrative",
            "core": "固定内容。" * 100,
            "reply_style": {"catchphrases": ["一段较长固定文本。" * 6, "第二段较长固定文字。" * 6]},
        }
    )
    async with Store.open(tmp_path / "isolated") as store:
        app = Harness(store, context_chars=1000, narrative_interval=3)
        actor = await app.approve_and_consent("alpha")
        for text in ("第一条旧消息", "第二条旧消息"):
            await store.save_turn(actor, text, "旧回复", persona_id=role.id)
        reply = await app.bot.chat(actor, "超过上下文范围。" * 250, persona=role)
        assert "消息过长" in reply and not app.model.calls
        assert len(await store.history(actor, 10, persona_id=role.id)) == 2


async def test_invalid_archive_waits_a_segment_and_recovers_after_reopen(tmp_path):
    from bigfatfish.model import Completion

    path = tmp_path / "isolated"
    async with Store.open(path) as store:
        app = Harness(store, history_turns=2, compress_after_turns=2)
        user = await app.approve_and_consent("alpha")
        for _ in range(4):
            await store.save_turn(user, "这是一条实例文本", "旧答复")

        async def malformed(messages, *, max_tokens, json_mode=False):
            return Completion("无效结构")

        app.model.complete = malformed
        await app.bot.compact(user)
        assert await app.bot.memories.deferred_at(user, "default") is not None
        assert len(await store.history(user, 20)) == 4
    async with Store.open(path) as store:
        reloaded = Harness(store, history_turns=2, compress_after_turns=2)
        await store.save_turn(user, "一次新的消息", "旧答复")
        await reloaded.bot.compact(user)
        assert not reloaded.model.calls
        await store.save_turn(user, "第二次新的消息", "旧答复")
        await reloaded.bot.compact(user)
        assert len(reloaded.model.calls) == 1
        assert await reloaded.bot.memories.deferred_at(user, "default") is None


async def test_v2_database_shaped_fixture_migrates_without_reclassifying_legacy(tmp_path):
    path = tmp_path / "schema2"
    async with Store.open(path) as store:
        await store.register("legacy")
        await store.consent("legacy")
        await store.save_turn("legacy", "仍在的短期对话", "原回复", persona_id="one")
        await store.compress(
            "legacy",
            0,
            "旧摘要",
            "旧偏好",
            persona_id="one",
            persona_version=7,
        )
        await store.add_usage("legacy", "fixture", 23, 17)
    with closing(sqlite3.connect(path)) as old:
        old.executescript(
            "DROP TABLE archive_retry; DROP TABLE narrative_state; "
            "DROP TABLE memory_items; PRAGMA user_version=2;"
        )
    async with Store.open(path) as store:
        assert await store._rows("PRAGMA user_version") == [(10,)]
        assert await store.history("legacy", 4, persona_id="one") == [
            (1, "仍在的短期对话", "原回复")
        ]
        assert await store.usage("legacy") == (1, 23, 17)
        book = MemoryBook(store)
        assert all(item.kind == "legacy" for item in await book.rows("legacy", "one"))
        assert await store._rows("SELECT DISTINCT persona_version FROM memory_items") == [(7,)]
    (backup,) = list((tmp_path / "backups").glob("*.sqlite3"))
    with closing(sqlite3.connect(backup)) as old:
        assert old.execute("PRAGMA user_version").fetchone() == (2,)
        assert old.execute("PRAGMA integrity_check").fetchone() == ("ok",)
