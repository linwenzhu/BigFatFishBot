import asyncio
import time
from pathlib import Path

from bigfatfish.daily_writing.repository import apply_reconciliation
from bigfatfish.daily_writing.schema import DAILY_SCHEMA
from bigfatfish.store import Store, fingerprint
from scripts import w4_history_import as importer

SCOPE = fingerprint("qq", "bot", "peer")[:32]


def build_db(path: Path):
    async def create():
        async with Store.open(path) as store:
            for statement in DAILY_SCHEMA:
                await store.db.execute(statement)
            await store.db.commit()

    asyncio.run(create())


async def seed(path: Path, scope=SCOPE, channel="qq"):
    async with Store.open(path) as store:
        await store.register(scope)
        await store.set_state(scope, "allowed")
        await store.consent(scope)
        await store.grant_model_consent(scope, "ep")
        await store.grant_persona(scope, "shen_jianwei", True)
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
            generation = await store.generation(scope)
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
                    generation,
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
    insert_turn(path, SCOPE, "今天聊了灯", "嗯，灯还亮着。", stamp, "key-1")
    connection = importer.connect(path)
    try:
        plan = importer.plan_scope(connection, SCOPE, now=now, retention_hours=72, role_version=13)
        assert plan is not None and len(plan["items"]) == 2
        assert {item.side for item, _ in plan["items"]} == {"user", "assistant"}
        assert plan["items"][0][0].stamp == int(stamp)
        applied = apply_reconciliation(connection, plan, now)
        assert applied["applied"] == 2
        assert (
            connection.execute("SELECT count(*) FROM dw_material WHERE history=1").fetchone()[0]
            == 2
        )
        assert connection.execute("SELECT count(*) FROM dw_history").fetchone()[0] == 0
        again = importer.plan_scope(connection, SCOPE, now=now, retention_hours=72, role_version=13)
        assert again["items"] == []
        assert again["existing"] == 2
        assert apply_reconciliation(connection, again, now)["applied"] == 0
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
    insert_turn(path, SCOPE, "旧话", "旧回复", old, "key-old")
    connection = importer.connect(path)
    try:
        plan = importer.plan_scope(connection, SCOPE, now=now, retention_hours=72, role_version=13)
        assert plan["items"] == []
        assert plan["skipped"]["expired"] == 2
    finally:
        connection.close()


def test_reconcile_standalone_batches_and_never_revives_deleted_source(tmp_path):
    path = tmp_path / "bot.sqlite3"
    build_db(path)
    asyncio.run(seed(path))
    now = time.time()
    stamp = int(now - 300)
    connection = importer.connect(path)
    try:
        generation = connection.execute(
            "SELECT revision FROM data_generation WHERE user_id=?", (SCOPE,)
        ).fetchone()[0]
        for i in range(2):
            connection.execute(
                """
                INSERT INTO inbound_tasks(id,channel,user_scope,message_key,digest,payload,
                    generation,phase,persona_id,created,updated)
                VALUES(?,?,?,?,?,?,?,'completed','shen_jianwei',?,?)
                """,
                (
                    f"task-{i}",
                    "qq",
                    SCOPE,
                    f"key-{i}",
                    "d",
                    "相同文本",
                    generation,
                    stamp,
                    stamp + 1,
                ),
            )
        connection.execute("UPDATE inbound_tasks SET batch_id='task-1'")
        connection.execute("INSERT INTO task_commits VALUES ('task-1',?,1)", ('{"version":13}',))
        connection.execute(
            "INSERT INTO outbound_parts VALUES ('a','task-1',0,'受理的部分','accepted')"
        )
        connection.execute(
            "INSERT INTO outbound_parts VALUES ('b','task-1',1,'不应导入','unknown')"
        )
        plan = importer.plan_scope(connection, SCOPE, now=now, retention_hours=72, role_version=13)
        assert {item.key for item, _ in plan["items"]} == {"u:task-0", "u:task-1", "v:a"}
        connection.execute("UPDATE inbound_tasks SET payload=NULL WHERE id='task-0'")
        assert (
            apply_reconciliation(connection, plan, now)["skipped"]
            == "source_or_authorization_changed"
        )
        assert connection.execute("SELECT count(*) FROM dw_material").fetchone() == (0,)
        plan = importer.plan_scope(connection, SCOPE, now=now, retention_hours=72, role_version=13)
        assert apply_reconciliation(connection, plan, now)["applied"] == 2
        assert connection.execute(
            "SELECT kind,delivery FROM dw_sources ORDER BY source"
        ).fetchall() == [("inbound", "received"), ("outbound", "accepted")]
    finally:
        connection.close()
