import logging
import sqlite3
from datetime import datetime, time, timedelta, timezone
from uuid import uuid4
from zoneinfo import ZoneInfo

from .settings import DailySettings

ROLE = "shen_jianwei"
log = logging.getLogger(__name__)


async def row(db, sql, params=()):
    async with db.execute(sql, params) as cursor:
        return await cursor.fetchone()


def window(zone, day):
    local = ZoneInfo(zone)
    return tuple(
        datetime.combine(date, time.min, tzinfo=local).timestamp()
        for date in (day, day + timedelta(days=1))
    )


async def guard(db, scope, generation, revision):
    return bool(
        await row(
            db,
            """SELECT 1 FROM dw_subscriptions s JOIN users u ON s.scope=u.id
           WHERE s.scope=? AND s.revision=? AND u.consent=1 AND u.state='allowed'
           AND ?=coalesce((SELECT revision FROM data_generation WHERE user_id=s.scope),'')""",
            (scope, revision, generation),
        )
    )


async def capture(db, operation, scope_query, params, stamp, retention):
    # A failed auxiliary write must not undo normal chat/receipt. Transaction is owned by Journal.
    await db.execute("SAVEPOINT daily_capture")
    try:
        await operation()
    except sqlite3.Error:
        await db.execute("ROLLBACK TO daily_capture")
        log.warning("daily_material_capture_failed")
        try:
            await db.execute(
                "INSERT INTO dw_gaps SELECT scope,?,? FROM dw_subscriptions WHERE scope=("
                + scope_query
                + ")",
                (stamp, stamp + retention, *params),
            )
        except sqlite3.Error:
            log.warning("daily_material_gap_marker_failed")
    finally:
        await db.execute("RELEASE daily_capture")


async def capture_inbound(db, ids, *, account, peer, version, retention, now):
    async def save():
        slots = ",".join("?" for _ in ids)
        await db.execute(
            f"""INSERT OR IGNORE INTO dw_material
              SELECT 'u:'||t.id,t.user_scope,t.generation,s.revision,?,t.created,'user',t.payload,
                     t.created+?
              FROM inbound_tasks t JOIN dw_subscriptions s ON s.scope=t.user_scope
              JOIN users u ON u.id=s.scope
              WHERE t.id IN ({slots}) AND s.account=? AND s.peer=? AND s.channel=t.channel
              AND s.persona=t.persona_id AND u.state='allowed' AND u.consent=1
              AND t.created>=s.since AND t.created>=s.model_since AND t.payload IS NOT NULL AND trim(t.payload) NOT LIKE '/%'""",
            (version, retention, *ids, account, peer),
        )
        await db.execute(
            """INSERT OR IGNORE INTO dw_captures
               SELECT t.id,m.scope,m.generation,m.consent,m.version,m.expires FROM inbound_tasks t
               JOIN dw_material m ON m.source='u:'||t.id WHERE t.id=?""",
            (ids[-1],),
        )

    await capture(
        db, save, "SELECT user_scope FROM inbound_tasks WHERE id=?", (ids[-1],), now, retention
    )


async def capture_reply(db, part, now, retention):
    async def save():
        await db.execute(
            """INSERT OR IGNORE INTO dw_material
               SELECT 'v:'||p.id,c.scope,c.generation,c.consent,c.version,?,'assistant',p.body,?+?
               FROM outbound_parts p JOIN dw_captures c ON c.anchor=p.task_id
               JOIN dw_subscriptions s ON s.scope=c.scope AND s.revision=c.consent
               JOIN users u ON u.id=c.scope
               WHERE p.id=? AND p.outcome='accepted' AND p.body IS NOT NULL AND u.consent=1
                 AND u.state='allowed' AND c.generation=coalesce(
                 (SELECT revision FROM data_generation WHERE user_id=c.scope),'')""",
            (now, now, retention, part),
        )

    await capture(
        db,
        save,
        "SELECT c.scope FROM dw_captures c JOIN outbound_parts p ON c.anchor=p.task_id WHERE p.id=?",
        (part,),
        now,
        retention,
    )


class DailyStore:
    def __init__(self, store):
        self.store = store

    async def config(self):
        values = await self.store._rows("SELECT revision,value FROM dw_config WHERE id=1")
        return (
            (values[0][0], DailySettings.model_validate_json(values[0][1]))
            if values
            else (0, DailySettings())
        )

    async def configure(self, revision, config):
        async with self.store.transaction():
            db = self.store.db
            saved = await row(db, "SELECT revision,value FROM dw_config WHERE id=1")
            if (saved[0] if saved else 0) != revision:
                return False
            previous = DailySettings.model_validate_json(saved[1]) if saved else DailySettings()
            if previous.timezone != config.timezone:
                # Effective at the first complete day in both the previous and new zone.
                now = datetime.now(timezone.utc)
                boundary = max(
                    window(zone, now.astimezone(ZoneInfo(zone)).date())[1]
                    for zone in (previous.timezone, config.timezone)
                )
                await db.execute(
                    "UPDATE dw_subscriptions SET pending_timezone=?,timezone_after=?",
                    (config.timezone, boundary),
                )
            await db.execute(
                "INSERT INTO dw_config VALUES(1,?,?) ON CONFLICT(id) DO UPDATE SET revision=excluded.revision,value=excluded.value",
                (revision + 1, config.model_dump_json()),
            )
        return True

    async def subscribe(self, message, endpoint, zone, now):
        return bool(
            await self.store._write(
                """INSERT OR IGNORE INTO dw_subscriptions(scope,channel,account,peer,persona,endpoint,since,revision,timezone)
               SELECT id,?,?,?,?,?,?,?,? FROM users WHERE id=? AND consent=1 AND state='allowed'""",
                (
                    message.channel,
                    message.account,
                    message.sender,
                    ROLE,
                    endpoint,
                    now,
                    uuid4().hex,
                    zone,
                    message.user,
                ),
            )
        )

    async def disable(self, scope):
        await self.store._write("DELETE FROM dw_subscriptions WHERE scope=?", (scope,))

    async def delivery(self, scope, enabled, now):
        async with self.store.transaction():
            await self.store.db.execute(
                "UPDATE dw_subscriptions SET delivery=?,delivery_since=? WHERE scope=?",
                (int(enabled), now if enabled else None, scope),
            )
            if not enabled:
                await self.store.db.execute(
                    """UPDATE dw_parts SET outcome='cancelled',lease=NULL WHERE outcome IN ('ready','rejected')
                       AND article IN (SELECT id FROM dw_jobs WHERE scope=?)""",
                    (scope,),
                )

    async def maintain(self, now):
        async with self.store.transaction():
            db = self.store.db
            for table in ("dw_captures", "dw_material", "dw_articles", "dw_gaps"):
                await db.execute(f"DELETE FROM {table} WHERE expires<=?", (now,))
            await db.execute(
                "UPDATE dw_jobs SET status='unknown',reason='interrupted' WHERE status='generating' AND updated<?",
                (now - 180,),
            )
            await db.execute(
                "UPDATE dw_parts SET outcome='unknown',lease=NULL WHERE outcome='sending' AND changed<?",
                (now - 90,),
            )
            await db.execute(
                "DELETE FROM dw_usage WHERE day<?",
                (
                    (datetime.fromtimestamp(now, timezone.utc) - timedelta(days=30))
                    .date()
                    .isoformat(),
                ),
            )
            await db.execute(
                "DELETE FROM dw_jobs WHERE updated<? AND NOT EXISTS(SELECT 1 FROM dw_articles a WHERE a.id=dw_jobs.id)",
                (now - 35 * 86400,),
            )
