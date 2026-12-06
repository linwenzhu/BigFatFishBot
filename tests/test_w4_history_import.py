import asyncio
import time
from pathlib import Path

from bigfatfish.daily_writing.schema import DAILY_SCHEMA
from bigfatfish.store import Store, fingerprint
from scripts import w4_history_import as importer


def build_db(path: Path):
    async def create():
        async with Store.open(path) as store:
            for statement in DAILY_SCHEMA:
                await store.db.execute(statement)
            await store.db.commit()

    asyncio.run(create())


async def seed(path: Path, scope="scope-a", channel="qq"):
    async with Store.open(path) as store:
        await store.register(scope)
        await store.set_state(scope, "allowed")
        await store.consent(scope)
        await store.db.execute(
            """INSERT INTO dw_subscriptions(scope,channel,account,peer,persona,endpoint,profile_key,
               since,revision,timezone,model_since,model_policy,manual_since,review_since)
               VALUES(?,?,?,?,?,?,?,?,?,?,?,4,?,?)""",
            (
                scope,
                channel,
                "bot",
                "peer",
                "shen_jianwei",
                "ep",
                "pk",
                1,
                "rev",
                "Asia/Shanghai",
                1,
                1,
                1,
            ),
        )
        await store.db.commit()


def insert_turn(path: Path, scope: str, question: str, answer: str, stamp: float, key: str):
    async def write():
        async with Store.open(path) as store:
            event = fingerprint(key)
            await store.db.execute(
                "INSERT INTO conversation_events(id,user_id,persona_id,persona_version,created,origin_hash) VALUES(?,?,?,?,?,?)",
                (event, scope, "shen_jianwei", 13, int(stamp), fingerprint(key)),
            )
            await store.db.execute(
                "INSERT INTO turns(user_id,persona_id,persona_version,question,answer,event_id) VALUES(?,?,?,?,?,?)",
                (scope, "shen_jianwei", 13, question, answer, event),
            )
            await store.db.execute(
                "INSERT INTO inbound_tasks(id,channel,user_scope,message_key,digest,payload,generation,phase,created,updated) "
                "VALUES(?,?,?,?,?,?,?,?,?,?)",
                (
                    "task-1",
                    "qq",
                    scope,
                    key,
                    "d",
                    question,
                    "rev",
                    "completed",
                    int(stamp),
                    int(stamp),
                ),
            )
            await store.db.commit()

    asyncio.run(write())


def test_import_is_scoped_idempotent_and_keeps_original_day(tmp_path):
    path = tmp_path / "bot.sqlite3"
    build_db(path)
    asyncio.run(seed(path))
    now = time.time()
    stamp = now - 3600
    insert_turn(path, "scope-a", "今天聊了灯", "嗯，灯还亮着。", stamp, "key-1")
    connection = importer.connect(path)
    try:
        plan = importer.plan_scope(
            connection, "scope-a", now=now, retention_hours=72, role_version=13
        )
        assert plan is not None and len(plan["items"]) == 2
        assert {item["side"] for item in plan["items"]} == {"user", "assistant"}
        assert plan["items"][0]["stamp"] == int(stamp)
        importer.apply_scope(connection, plan, now)
        assert (
            connection.execute("SELECT count(*) FROM dw_material WHERE history=1").fetchone()[0]
            == 2
        )
        assert connection.execute("SELECT count(*) FROM dw_history").fetchone()[0] == 1
        again = importer.plan_scope(
            connection, "scope-a", now=now, retention_hours=72, role_version=13
        )
        assert again["items"] == []
        assert again["existing"] == 2
        importer.apply_scope(connection, again, now)
        assert connection.execute("SELECT count(*) FROM dw_material").fetchone()[0] == 2
        assert connection.execute("PRAGMA integrity_check").fetchone()[0] == "ok"
    finally:
        connection.close()


def test_import_skips_older_than_retention(tmp_path):
    path = tmp_path / "bot.sqlite3"
    build_db(path)
    asyncio.run(seed(path))
    now = time.time()
    old = now - 80 * 3600
    insert_turn(path, "scope-a", "旧话", "旧回复", old, "key-old")
    connection = importer.connect(path)
    try:
        plan = importer.plan_scope(
            connection, "scope-a", now=now, retention_hours=72, role_version=13
        )
        assert plan["items"] == []
        assert plan["skipped"]["expired"] == 2
    finally:
        connection.close()
