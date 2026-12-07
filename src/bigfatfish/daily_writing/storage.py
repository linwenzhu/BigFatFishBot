import logging
import sqlite3
from datetime import datetime, time, timedelta, timezone
from hmac import digest as hmac_digest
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


async def provider_binding(db, scope, profile):
    if not getattr(profile, "manual_only", False):
        match = await row(
            db,
            "SELECT profile_key FROM dw_subscriptions WHERE scope=? AND profile_key=?",
            (scope, profile.key),
        )
    else:
        match = await row(
            db,
            """SELECT g.grant_id FROM dw_provider_grants g
               JOIN dw_subscriptions s ON s.scope=g.scope AND s.revision=g.consent
               WHERE g.scope=? AND g.profile=? AND g.profile_key=?""",
            (scope, profile.name, profile.key),
        )
    return match[0] if match else None


async def mark_once(db, scope, day, start, end, now):
    await db.execute("INSERT OR IGNORE INTO dw_secret VALUES(1,randomblob(32))")
    secret = (await row(db, "SELECT secret FROM dw_secret WHERE id=1"))[0]
    opaque = hmac_digest(secret, scope.encode(), "sha256").hex()
    if await row(
        db,
        "SELECT 1 FROM dw_once WHERE opaque=? AND expires>? AND (day=? OR (start<? AND end>?))",
        (opaque, now, day, end, start),
    ):
        return False
    await db.execute(
        "INSERT OR REPLACE INTO dw_once VALUES(?,?,?,?,?)",
        (opaque, day, start, end, now + 49 * 3600),
    )
    return True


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


async def capture_inbound(
    db, ids, *, account, peer, version, retention, now, revision=0, profile_key=None
):
    async def save():
        slots = ",".join("?" for _ in ids)
        await db.execute(
            f"""INSERT OR IGNORE INTO dw_material
              SELECT 'u:'||t.id,t.user_scope,t.generation,s.revision,?,t.created,'user',t.payload,
                     t.created+min(?,CASE WHEN t.created>=s.extended_since
                     THEN s.retention_hours*3600 ELSE min(s.retention_hours,72)*3600 END),0
              FROM inbound_tasks t JOIN dw_subscriptions s ON s.scope=t.user_scope
              JOIN users u ON u.id=s.scope
              WHERE t.id IN ({slots}) AND s.account=? AND s.peer=? AND s.channel=t.channel
              AND s.capture_paused=0 AND s.model_policy=4 AND (? IS NULL OR s.profile_key=?) AND s.persona=t.persona_id AND u.state='allowed' AND u.consent=1
              AND t.created>=s.since AND t.created>=s.model_since AND t.payload IS NOT NULL AND trim(t.payload) NOT LIKE '/%'""",
            (version, retention, *ids, account, peer, profile_key, profile_key),
        )
        captured = await row(
            db, "SELECT scope,consent,stamp FROM dw_material WHERE source=?", ("u:" + ids[-1],)
        )
        if captured:
            scope, consent, stamp = captured
            await db.execute(
                "UPDATE dw_coverage SET end=? WHERE scope=? AND end IS NULL AND (revision<>? OR consent<>?)",
                (stamp, scope, revision, consent),
            )
            await db.execute(
                """INSERT OR IGNORE INTO dw_coverage SELECT ?,?,?,?,NULL WHERE NOT EXISTS(
                    SELECT 1 FROM dw_coverage WHERE scope=? AND end IS NULL)""",
                (scope, consent, revision, stamp, scope),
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


async def capture_reply(db, part, now, retention, profile_key=None):
    async def save():
        await db.execute(
            """INSERT OR IGNORE INTO dw_material
               SELECT 'v:'||p.id,c.scope,c.generation,c.consent,c.version,?,'assistant',p.body,?+min(?,CASE WHEN ?>=s.extended_since THEN s.retention_hours*3600 ELSE min(s.retention_hours,72)*3600 END),0
               FROM outbound_parts p JOIN dw_captures c ON c.anchor=p.task_id
               JOIN dw_subscriptions s ON s.scope=c.scope AND s.revision=c.consent
               JOIN users u ON u.id=c.scope
               JOIN task_commits t ON t.task_id=p.task_id
               WHERE t.proposal IS NOT NULL AND json_valid(t.proposal)
                 AND json_extract(t.proposal,'$.version')=c.version AND p.id=? AND p.outcome='accepted' AND p.body IS NOT NULL AND u.consent=1
                 AND u.state='allowed' AND s.capture_paused=0 AND s.model_policy=4
                 AND (? IS NULL OR s.profile_key=?) AND c.generation=coalesce(
                 (SELECT revision FROM data_generation WHERE user_id=c.scope),'')""",
            (now, now, retention, now, part, profile_key, profile_key),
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
            await db.execute(
                "INSERT INTO dw_config VALUES(1,?,?) ON CONFLICT(id) DO UPDATE SET revision=excluded.revision,value=excluded.value",
                (revision + 1, config.model_dump_json()),
            )
        return True

    async def subscribe(self, message, endpoint, profile_key, zone, now):
        return bool(
            await self.store._write(
                """INSERT OR IGNORE INTO dw_subscriptions(scope,channel,account,peer,persona,endpoint,profile_key,since,revision,timezone)
               SELECT id,?,?,?,?,?,?,?,?,? FROM users WHERE id=? AND consent=1 AND state='allowed'""",
                (
                    message.channel,
                    message.account,
                    message.sender,
                    ROLE,
                    endpoint,
                    profile_key,
                    now,
                    uuid4().hex,
                    zone,
                    message.user,
                ),
            )
        )

    async def disable(self, scope):
        await self.store._write("DELETE FROM dw_subscriptions WHERE scope=?", (scope,))

    async def grant_provider(self, scope, consent, name, profile_key, now):
        return bool(
            await self.store._write(
                """INSERT INTO dw_provider_grants(scope,profile,profile_key,consent,grant_id,granted)
                   SELECT s.scope,?,?,s.revision,?,? FROM dw_subscriptions s JOIN users u ON u.id=s.scope
                   WHERE s.scope=? AND s.revision=? AND s.model_since IS NOT NULL AND s.model_policy=4
                     AND u.consent=1 AND u.state='allowed'
                   ON CONFLICT(scope,profile) DO UPDATE SET profile_key=excluded.profile_key,
                     consent=excluded.consent,grant_id=excluded.grant_id,granted=excluded.granted
                   WHERE dw_provider_grants.profile_key<>excluded.profile_key
                      OR dw_provider_grants.consent<>excluded.consent""",
                (name, profile_key, uuid4().hex, now, scope, consent),
            )
        )

    async def retract_provider(self, scope, name):
        await self.store._write(
            "DELETE FROM dw_provider_grants WHERE scope=? AND profile=?", (scope, name)
        )

    async def delivery(self, scope, enabled, now):
        async with self.store.transaction():
            await self.store.db.execute(
                "UPDATE dw_subscriptions SET delivery=?,delivery_since=? WHERE scope=?",
                (int(enabled), now if enabled else None, scope),
            )
            if not enabled:
                await self.store.db.execute(
                    """UPDATE dw_parts SET outcome='cancelled',lease=NULL WHERE outcome IN ('ready','rejected','leased')
                       AND article IN (SELECT id FROM dw_jobs WHERE scope=? AND intent='auto')""",
                    (scope,),
                )

    async def grant_extra(self, scope, revision, kind, now):
        field = {"manual": "manual_since", "review": "review_since"}[kind]
        await self.store._write(
            f"""UPDATE dw_subscriptions SET {field}=? WHERE scope=? AND revision=?
                AND model_since IS NOT NULL""",
            (now, scope, revision),
        )

    async def retract(self, scope, kind):
        field = {"manual": "manual_since", "review": "review_since"}[kind]
        async with self.store.transaction():
            db = self.store.db
            await db.execute(f"UPDATE dw_subscriptions SET {field}=NULL WHERE scope=?", (scope,))
            if kind == "manual":
                await db.execute(
                    """UPDATE dw_parts SET outcome='cancelled',lease=NULL,instance=NULL WHERE article IN
                       (SELECT id FROM dw_jobs WHERE scope=? AND intent='manual')
                        AND outcome IN ('ready','leased','rejected','waiting_limit','waiting_context')""",
                    (scope,),
                )
                await db.execute(
                    """UPDATE dw_jobs SET intent=NULL,delivery_until=NULL
                       WHERE scope=? AND intent='manual' AND status IN ('pending','generating','generated')""",
                    (scope,),
                )

    async def pause_capture(self, scope, pause, now):
        async with self.store.transaction():
            db = self.store.db
            await db.execute(
                "UPDATE dw_subscriptions SET capture_paused=? WHERE scope=?", (int(pause), scope)
            )
            if pause:
                await db.execute(
                    "UPDATE dw_coverage SET end=? WHERE scope=? AND end IS NULL", (now, scope)
                )

    async def retention(self, scope, revision, hours, days, now):
        async with self.store.transaction():
            db = self.store.db
            cursor = await db.execute(
                """UPDATE dw_subscriptions SET retention_hours=?,article_days=?,extended_since=?
                   WHERE scope=? AND revision=?""",
                (hours, days, now, scope, revision),
            )
            if cursor.rowcount:
                await db.execute(
                    "UPDATE dw_material SET expires=min(expires,stamp+?) WHERE scope=?",
                    (hours * 3600, scope),
                )
                await db.execute(
                    "DELETE FROM dw_material WHERE scope=? AND expires<=?", (scope, now)
                )
                await db.execute(
                    """UPDATE dw_articles SET expires=min(expires,
                        coalesce((SELECT article_created FROM dw_jobs WHERE id=dw_articles.id),expires)+?)
                       WHERE id IN (SELECT id FROM dw_jobs WHERE scope=?)""",
                    (days * 86400, scope),
                )
                await db.execute(
                    "DELETE FROM dw_articles WHERE expires<=? AND id IN (SELECT id FROM dw_jobs WHERE scope=?)",
                    (now, scope),
                )

    async def apply_limits(self, config, now):
        async with self.store.transaction():
            db = self.store.db
            await db.execute("UPDATE dw_coverage SET end=? WHERE end IS NULL", (now,))
            await db.execute(
                "UPDATE dw_material SET expires=min(expires,stamp+?)",
                (config.retention_hours * 3600,),
            )
            await db.execute("DELETE FROM dw_material WHERE expires<=?", (now,))
            await db.execute(
                """UPDATE dw_articles SET expires=min(expires,
                   coalesce((SELECT article_created FROM dw_jobs WHERE id=dw_articles.id),expires)+?)""",
                (config.article_days * 86400,),
            )
            await db.execute("DELETE FROM dw_articles WHERE expires<=?", (now,))
            if not config.enabled or not config.auto_enabled:
                await db.execute(
                    """UPDATE dw_parts SET outcome='cancelled',lease=NULL,instance=NULL
                       WHERE article IN (SELECT id FROM dw_jobs WHERE intent='auto' OR ?)
                       AND outcome IN ('ready','leased','rejected','waiting_context','waiting_limit')""",
                    (not config.enabled,),
                )
                await db.execute(
                    """UPDATE dw_jobs SET delivery_until=? WHERE intent='auto' OR ?""",
                    (now, not config.enabled),
                )

    async def maintain(self, now):
        async with self.store.transaction():
            db = self.store.db
            for table in (
                "dw_captures",
                "dw_material",
                "dw_articles",
                "dw_gaps",
                "dw_once",
                "dw_literary_materials",
            ):
                await db.execute(f"DELETE FROM {table} WHERE expires<=?", (now,))
            await db.execute("DELETE FROM dw_coverage WHERE end<=?", (now - 31 * 86400,))
            await db.execute(
                """UPDATE dw_parts SET outcome='cancelled',lease=NULL,instance=NULL
                   WHERE article IN (SELECT id FROM dw_jobs WHERE delivery_until<=?)
                   AND outcome IN ('ready','leased','rejected','waiting_context','waiting_limit')""",
                (now,),
            )
            await db.execute(
                "UPDATE dw_jobs SET status='unknown',reason='interrupted' WHERE status='generating' AND updated<?",
                (now - 180,),
            )
            await db.execute(
                "UPDATE dw_parts SET outcome='ready',lease=NULL,instance=NULL WHERE outcome='leased' AND changed<?",
                (now - 30,),
            )
            await db.execute(
                "UPDATE dw_parts SET outcome='unknown' WHERE outcome='sending' AND changed<?",
                (now - 90,),
            )
            cutoff = (
                (datetime.fromtimestamp(now, timezone.utc) - timedelta(days=30)).date().isoformat()
            )
            await db.execute(
                """DELETE FROM dw_usage WHERE day<?
                   AND (stage='legacy' OR (stage IN ('settled','released') AND blocked=0))""",
                (cutoff,),
            )
            await db.execute(
                """UPDATE dw_stage_attempts SET user_scope=NULL
                   WHERE day<? AND stage IN ('settled','released','unknown') AND user_scope IS NOT NULL""",
                (cutoff,),
            )
            await db.execute(
                """DELETE FROM dw_stage_attempts WHERE day<?
                   AND stage IN ('settled','released') AND reason IS NULL""",
                (cutoff,),
            )
            await db.execute(
                "DELETE FROM dw_jobs WHERE updated<? AND NOT EXISTS(SELECT 1 FROM dw_articles a WHERE a.id=dw_jobs.id)",
                (now - 35 * 86400,),
            )
