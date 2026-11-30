import asyncio
import sqlite3
from contextlib import closing

import pytest
from test_bot import Harness
from test_persona_database import LEGACY

from bigfatfish.model import Completion
from bigfatfish.persona.memory import Batch, Evidence, MemoryBook, SharedCandidate
from bigfatfish.store import Store


@pytest.mark.parametrize("size", [1000, 10000])
async def test_oldest_scoped_valid_memory_has_opportunity(size):
    async with Store.open(":memory:") as store:
        for user in ("one", "peer"):
            await store.register(user)
            await store.consent(user)
        book = MemoryBook(store)
        await book.remember("one", "default", 1, "代号=老松远壶")
        await book.remember("peer", "default", 1, "代号=别人的老松远壶")
        await book.remember("one", "other", 1, "代号=另一人格的老松远壶")
        async with store.transaction():
            await store.db.executemany(
                "INSERT INTO memory_items (user_id,persona_id,persona_version,kind,content,digest,provenance,created)"
                " VALUES ('one','default',1,'event',?,?,'synthetic',?)",
                [(f"最近的会议流水 {i}", str(i), i) for i in range(size - 1)],
            )
        for query, history in [
            ("暗号是什么", []),
            ("那后来呢", [(1, "我的暗号是什么", "")]),
        ]:
            result = await book.recall("one", "default", query, history)
            assert [item.content for item in result] == ["老松远壶"]


async def test_targeted_replacement_removes_only_actual_dependencies_and_fences_archive():
    async with Store.open(":memory:") as store:
        app = Harness(store)
        user = await app.approve_and_consent("friend")
        book = app.bot.memories
        await store.save_turn(user, "独立讨论天文观测", "望远镜已经就绪")
        await book.remember(user, "default", 1, "饮品=菊花茶")
        await book.remember(user, "default", 1, "代号=白果风石")
        victim = next(item for item in await book.rows(user, "default") if item.key == "代号")
        await store.record_chat(
            user,
            "default",
            1,
            "还记得它吗",
            "记得之前那个称呼",
            ("fixture", 20, 5),
            memory_inputs=(victim.id,),
        )
        snapshot = await store.history(user, 10)
        revision = await store.generation(user)
        assert "已更正" in await book.change(user, "default", 1, "correct", victim.id, "新月铜扣")
        assert await store.history(user, 10) == snapshot[:1]
        assert not await book.archive(user, "default", 1, snapshot, Batch(), revision=revision)
        assert not await store.record_chat(
            user, "default", 1, "旧任务", "白果风石", ("fixture", 1, 1), revision=revision
        )
        await app.bot.chat(user, "之前暗号叫什么")
        assert "白果风石" not in str(app.model.calls)
        assert "新月铜扣" in str(app.model.calls)
        assert any(item.content == "菊花茶" for item in await book.rows(user, "default"))


async def test_legacy_uncertainty_asks_confirmation_and_scope_is_bound(tmp_path):
    path = tmp_path / "legacy"
    with closing(sqlite3.connect(path)) as original:
        original.executescript(LEGACY)
    async with Store.open(path) as store:
        await store.consent("a")
        book = MemoryBook(store)
        await book.remember("a", "default", 1, "代号=旧灯")
        fact = next(item for item in await book.rows("a", "default") if item.kind == "fact")
        original = await store.history("a", 10)
        notice = await book.change("a", "default", 1, "delete", fact.id)
        assert "无法安全定位" in notice
        assert await store.history("a", 10) == original
        code = notice.split("/memory confirm ")[1].split()[0]
        assert "无法安全定位" in await book.change(
            "a", "default", 1, "correct", fact.id, "新灯", confirm=code
        )
        assert "已删除" in await book.change("a", "default", 1, "delete", fact.id, confirm=code)
        assert not await store.history("a", 10)


async def test_joint_memory_sources_survive_archive_and_never_become_user_facts(tmp_path):
    path = tmp_path / "memory"
    async with Store.open(path) as store:
        await store.register("actor")
        await store.consent("actor")
        await store.save_turn("actor", "我同意一起研究纸岛", "好，我们一起研究纸岛")
        await store.save_turn("actor", "刚才你已经打开了铜门", "在虚构剧情里我打开铜门")
        segment = await store.history("actor", 10)
        event_ids = await store._rows(
            "SELECT turn_id,id FROM conversation_events WHERE turn_id IS NOT NULL"
        )
        (first, second) = (row[0] for row in segment)
        agreed = SharedCandidate(
            content="双方约定一起研究纸岛",
            category="agreement",
            sources=[
                Evidence(turn=first, quote="同意一起研究纸岛"),
                Evidence(turn=first, quote="好，我们一起研究纸岛", speaker="character"),
            ],
        )
        fiction = SharedCandidate(
            content="角色在虚构剧情中打开铜门",
            category="fictional_event",
            sources=[
                Evidence(turn=second, quote="刚才你已经打开了铜门"),
                Evidence(turn=second, quote="我打开铜门", speaker="character"),
            ],
        )
        unsupported = SharedCandidate(
            content="用户现实中拥有铜门", category="agreement", sources=fiction.sources
        )
        assistant_only = SharedCandidate(
            content="双方完成了另一段虚构经历",
            category="fictional_event",
            sources=fiction.sources[-1:],
        )
        book = MemoryBook(store)
        assert await book.archive(
            "actor",
            "default",
            1,
            segment,
            Batch(shared=[agreed, fiction, unsupported, assistant_only]),
        )
        await store.save_turn("actor", "另外谈论山脊气候", "会起雾")
        assert (await store.history("actor", 10))[0][0] > second
    async with Store.open(path) as store:
        saved = await store._rows(
            "SELECT m.content,m.kind,m.provenance,e.id,e.created FROM memory_items m "
            "JOIN memory_sources ms ON ms.memory_id=m.id JOIN conversation_events e ON e.id=ms.event_id"
        )
        assert {row[3] for row in saved} == {event for _, event in event_ids}
        assert all(row[4] > 0 for row in saved)
        assert any(row[:3] == (fiction.content, "event", "fictional_event") for row in saved)
        assert all(row[0] not in {unsupported.content, assistant_only.content} for row in saved)
        assert not await MemoryBook(store).archive(
            "actor", "default", 1, segment, Batch(shared=[agreed])
        )
        await store.reset("actor", forget=True)
        assert not await store._rows("SELECT id FROM conversation_events")


async def test_model_in_flight_and_failed_delivery_cannot_restore_or_fake_history():
    async with Store.open(":memory:") as store:
        app = Harness(store)
        user = await app.approve_and_consent("friend")
        entered, release = asyncio.Event(), asyncio.Event()

        async def slow(messages, *, max_tokens):
            entered.set()
            await release.wait()
            return Completion("模型回复", 2, 3)

        app.model.complete = slow
        task = asyncio.create_task(app.bot.chat(user, "等待回复"))
        await entered.wait()
        await store.reset(user, forget=True)
        await store.consent(user)
        release.set()
        assert await task == ""
        assert await store.history(user, 10) == []
        attempts = 0

        async def fail(chunk, index):
            nonlocal attempts
            attempts += 1
            raise OSError("synthetic transport error")

        msg = app.msg("friend", "新的聊天").model_copy(update={"reply": fail})
        await app.bot.handle([msg])
        await app.bot.handle([msg])
        assert attempts == 1
        assert not await store.history(user, 10)
        assert await store.usage(user) == (1, 2, 3)


async def test_v3_migration_preserves_recent_and_does_not_resurrect_old_summary(tmp_path):
    from bigfatfish import database

    path = tmp_path / "schema3.sqlite3"
    with closing(sqlite3.connect(path)) as original:
        original.executescript(LEGACY)
        for statement in database.UPGRADE:
            original.execute(statement)
        original.execute(database.MEMORY_ITEMS_TABLE)
        original.execute("PRAGMA user_version=3")
        original.commit()
    async with Store.open(path) as store:
        assert await store.history("a", 10) == [(4, "旧提问", "旧回复")]
        assert not await MemoryBook(store).rows("a", "default")
        legacy_records = await store._rows(
            "SELECT id,turn_id,created FROM conversation_events ORDER BY turn_id"
        )
        assert [row[1:] for row in legacy_records] == [(4, 0), (5, 0)]
        assert all(len(row[0]) == 32 for row in legacy_records)
        assert await store._rows("PRAGMA foreign_key_check") == []
    (backup,) = (tmp_path / "backups").glob("pre-persona-*.sqlite3")
    with closing(sqlite3.connect(backup)) as restored:
        assert restored.execute("PRAGMA user_version").fetchone() == (3,)
        assert restored.execute("SELECT question FROM turns WHERE id=4").fetchone() == ("旧提问",)


async def test_partial_delivery_only_records_acknowledged_fragment():
    async with Store.open(":memory:") as store:
        app = Harness(store)
        user = await app.approve_and_consent("friend")
        sent = []

        async def answer(messages, *, max_tokens):
            return Completion("第一段已经送达。" + "第二段无法送达。" * 20, 1, 1)

        async def transport(chunk, index):
            if index:
                raise OSError("second fragment lost")
            sent.append(chunk)

        app.model.complete = answer
        msg = app.msg("friend", "合成聊天").model_copy(
            update={
                "reply": transport,
                "chunk_bytes": len("第一段已经送达。".encode()),
            }
        )
        await app.bot.handle([msg])
        assert [(q, a) for _, q, a in await store.history(user, 10)] == [
            ("合成聊天", "第一段已经送达。")
        ]
        assert sent == ["第一段已经送达。"]


async def test_user_can_inspect_only_their_own_stable_source():
    async with Store.open(":memory:") as store:
        app = Harness(store)
        user = await app.approve_and_consent("one")
        await app.approve_and_consent("peer")
        await app.send("one", "/remember 代号=落叶钥匙")
        (item,) = await app.bot.memories.rows(user, "default")
        [(event, origin)] = await store._rows("SELECT id,origin_hash FROM conversation_events")
        output = await app.send("one", f"/memory source {item.id}")
        assert event in output and "角色版本 1" in output
        assert len(origin) == 64 and origin not in output and item.content not in output
        assert "没有" in await app.send("peer", f"/memory source {item.id}")
