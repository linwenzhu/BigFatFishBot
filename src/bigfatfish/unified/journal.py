"""SQLite history of V2 task identities and per-part delivery decisions."""

import json
import time
from uuid import uuid4

from ..daily_writing.storage import capture_inbound, capture_reply

BODY_TTL = 24 * 3600
KEY_TTL = 7 * 24 * 3600

SCHEMA = (
    """CREATE TABLE IF NOT EXISTS inbound_tasks (
        id TEXT PRIMARY KEY, channel TEXT NOT NULL, user_scope TEXT NOT NULL,
        message_key TEXT NOT NULL UNIQUE, digest TEXT NOT NULL, payload TEXT,
        generation TEXT NOT NULL, phase TEXT NOT NULL, batch_id TEXT REFERENCES inbound_tasks(id),
        persona_id TEXT, created INTEGER NOT NULL, updated INTEGER NOT NULL, attempts INTEGER NOT NULL DEFAULT 0
    )""",
    """CREATE INDEX IF NOT EXISTS inbound_task_age ON inbound_tasks(created)""",
    """CREATE INDEX IF NOT EXISTS inbound_task_scope ON inbound_tasks(user_scope,phase)""",
    """CREATE INDEX IF NOT EXISTS inbound_task_batch ON inbound_tasks(batch_id)""",
    """CREATE TABLE IF NOT EXISTS outbound_parts (
        id TEXT PRIMARY KEY, task_id TEXT NOT NULL REFERENCES inbound_tasks(id) ON DELETE CASCADE,
        position INTEGER NOT NULL, body TEXT, outcome TEXT NOT NULL,
        UNIQUE(task_id,position)
    )""",
    """CREATE TABLE IF NOT EXISTS task_commits (
        task_id TEXT PRIMARY KEY REFERENCES inbound_tasks(id) ON DELETE CASCADE,
        proposal TEXT, committed INTEGER NOT NULL DEFAULT 0
    )""",
    """CREATE TABLE IF NOT EXISTS admin_audit (
        id INTEGER PRIMARY KEY, action TEXT NOT NULL, target TEXT NOT NULL,
        ok INTEGER NOT NULL, created INTEGER NOT NULL
    )""",
    """CREATE TRIGGER IF NOT EXISTS cancel_inbound_on_privacy_change
    AFTER UPDATE OF consent,state ON users
    WHEN (OLD.consent=1 AND NEW.consent=0) OR NEW.state='blocked'
    BEGIN
        UPDATE task_commits SET proposal=NULL
        WHERE task_id IN (SELECT id FROM inbound_tasks WHERE user_scope=NEW.id);
        UPDATE outbound_parts SET body=NULL, outcome=CASE
            WHEN outcome='ready' THEN 'cancelled' ELSE outcome END
        WHERE task_id IN (SELECT id FROM inbound_tasks WHERE user_scope=NEW.id);
        UPDATE inbound_tasks SET payload=NULL, phase=CASE
            WHEN EXISTS(SELECT 1 FROM outbound_parts p WHERE p.task_id=inbound_tasks.id AND p.outcome='sending')
            THEN 'unknown'
            WHEN phase IN ('received','processing') THEN 'cancelled' ELSE phase END
        WHERE user_scope=NEW.id;
    END""",
)

SELECT = """SELECT id, channel, user_scope, digest, payload, generation,
                   phase, batch_id, persona_id, attempts
            FROM inbound_tasks"""


class Journal:
    def __init__(self, store):
        self.store = store
        self.qq_recovery = False

    async def by_key(self, key):
        rows = await self.store._rows(SELECT + " WHERE message_key=?", (key,))
        return rows[0] if rows else None

    async def by_id(self, channel, identifier):
        rows = await self.store._rows(SELECT + " WHERE channel=? AND id=?", (channel, identifier))
        return rows[0] if rows else None

    async def insert(self, channel, user, key, digest, body, *, route=None):
        identifier, now = uuid4().hex, int(time.time())
        async with self.store.transaction():
            async with self.store.db.execute(
                "SELECT consent,state FROM users WHERE id=?", (user,)
            ) as cursor:
                row = await cursor.fetchone()
            async with self.store.db.execute(
                "SELECT revision FROM data_generation WHERE user_id=?", (user,)
            ) as cursor:
                revision = await cursor.fetchone()
            async with self.store.db.execute(
                "SELECT 1 FROM seen WHERE fingerprint=? AND expires>?", (key, now)
            ) as cursor:
                old = await cursor.fetchone()
            await self.store.db.execute(
                "INSERT INTO inbound_tasks VALUES (?,?,?,?,?,?,?,?,NULL,NULL,?,?,0)",
                (
                    identifier,
                    channel,
                    user,
                    key,
                    digest,
                    body if row and row[0] and row[1] != "blocked" and not old else None,
                    revision[0] if revision else "",
                    "completed" if old else "received",
                    now,
                    now,
                ),
            )
            if self.qq_recovery and route and row and row[0] and row[1] != "blocked" and not old:
                await self.store.db.execute(
                    "INSERT INTO d13_qq_routes VALUES (?,?,?,?,?,?)", (identifier, *route)
                )
        return await self.by_id(channel, identifier)

    async def routable(self, account, limit=32):
        if not self.qq_recovery:
            return []
        return await self.store._rows(
            """SELECT t.id,r.sender,r.message_id,t.payload,r.chunk_bytes,r.max_parts
               FROM d13_qq_routes r JOIN inbound_tasks t ON t.id=r.task_id
               WHERE r.account=? AND t.payload IS NOT NULL AND t.created>?
                 AND t.phase IN ('received','processing')
               ORDER BY t.created,t.id LIMIT ?""",
            (account, int(time.time()) - BODY_TTL, limit),
        )

    async def begin(self, identifiers, persona_id, *, daily=None):
        placeholders = ",".join("?" for _ in identifiers)
        async with self.store.transaction():
            async with self.store.db.execute(
                "SELECT id FROM inbound_tasks WHERE id IN (" + placeholders + ") "
                "AND phase IN ('received','processing') "
                "AND generation=coalesce((SELECT revision FROM data_generation WHERE user_id=user_scope),'')",
                identifiers,
            ) as cursor:
                eligible = {row[0] for row in await cursor.fetchall()}
            ordered = [identifier for identifier in identifiers if identifier in eligible]
            if ordered:
                selection = ",".join("?" for _ in ordered)
                await self.store.db.execute(
                    "UPDATE inbound_tasks SET phase='processing',batch_id=?,persona_id=?,updated=?,attempts=attempts+1 "
                    "WHERE id IN (" + selection + ")",
                    (ordered[-1], persona_id, int(time.time()), *ordered),
                )
                if daily:
                    await capture_inbound(self.store.db, ordered, **daily)
        return eligible

    async def refresh_control(self, identifier, generation, privacy_ack):
        await self.store._write(
            """UPDATE inbound_tasks SET generation=?,payload=NULL,phase='processing'
               WHERE id=? AND (phase='processing' OR (? AND phase='cancelled'))""",
            (generation, identifier, privacy_ack),
        )

    async def proposal(self, identifier):
        rows = await self.store._rows(
            "SELECT proposal FROM task_commits WHERE task_id=? AND committed=0", (identifier,)
        )
        return json.loads(rows[0][0]) if rows and rows[0][0] else None

    async def propose(self, identifier, plan):
        await self.store._write(
            """INSERT INTO task_commits (task_id,proposal)
               SELECT id,? FROM inbound_tasks WHERE id=? AND payload IS NOT NULL AND phase='processing'
               AND generation=coalesce((SELECT revision FROM data_generation WHERE user_id=user_scope),'')
               ON CONFLICT(task_id) DO UPDATE SET proposal=excluded.proposal WHERE committed=0""",
            (json.dumps(plan, ensure_ascii=False), identifier),
        )

    async def parts(self, identifier):
        return await self.store._rows(
            "SELECT id,position,body,outcome FROM outbound_parts WHERE task_id=? ORDER BY position",
            (identifier,),
        )

    async def stage(self, identifier, chunks):
        async with self.store.transaction():
            await self.store.db.executemany(
                """INSERT OR IGNORE INTO outbound_parts
                   SELECT ?, id, ?, CASE WHEN payload IS NULL THEN NULL ELSE ? END, 'ready'
                   FROM inbound_tasks WHERE id=? AND phase='processing'""",
                [(uuid4().hex, index, body, identifier) for index, body in enumerate(chunks)],
            )
        return await self.parts(identifier)

    async def transition(self, part, before, after, *, local_availability=True, daily=None):
        if after == "accepted" and daily:
            async with self.store.transaction():
                cursor = await self.store.db.execute(
                    "UPDATE outbound_parts SET outcome=? WHERE id=? AND outcome=?",
                    (after, part, before),
                )
                if cursor.rowcount:
                    await capture_reply(self.store.db, part, *daily)
                return bool(cursor.rowcount)
        guard = ""
        if after == "sending":
            guard = """
              AND EXISTS (
                SELECT 1 FROM inbound_tasks t WHERE t.id=outbound_parts.task_id
                AND t.phase='processing'
                AND t.generation=coalesce((SELECT revision FROM data_generation WHERE user_id=t.user_scope),'')
                AND (?=0 OR NOT EXISTS(SELECT 1 FROM task_commits c WHERE c.task_id=t.id AND c.proposal IS NOT NULL)
                     OR NOT EXISTS(SELECT 1 FROM persona_availability a WHERE a.persona_id=t.persona_id AND a.enabled=0))
                AND NOT EXISTS (
                    SELECT 1 FROM task_commits c WHERE c.task_id=t.id
                    AND json_extract(c.proposal,'$.selection') != coalesce(
                        (SELECT persona_id FROM persona_selection WHERE user_id=t.user_scope),'default'
                    )
                )
              )"""
        return bool(
            await self.store._write(
                "UPDATE outbound_parts SET outcome=? WHERE id=? AND outcome=?" + guard,
                (after, part, before, int(local_availability)) if guard else (after, part, before),
            )
        )

    async def finish(self, anchor, state):
        async with self.store.transaction():
            await self.store.db.execute(
                """INSERT OR IGNORE INTO seen SELECT message_key,? FROM inbound_tasks
                   WHERE channel='ilink' AND (id=? OR batch_id=?)""",
                (int(time.time()) + KEY_TTL, anchor, anchor),
            )
            if self.qq_recovery:
                await self.store.db.execute(
                    """DELETE FROM d13_qq_routes WHERE task_id IN
                       (SELECT id FROM inbound_tasks WHERE id=? OR batch_id=?)""",
                    (anchor, anchor),
                )
            await self.store.db.execute(
                """UPDATE inbound_tasks SET phase=?,payload=NULL,updated=?
                   WHERE (id=? OR batch_id=?) AND phase IN ('processing','received')""",
                (state, int(time.time()), anchor, anchor),
            )
            if state != "unknown":
                await self.store.db.execute(
                    "UPDATE task_commits SET proposal=NULL WHERE task_id=?", (anchor,)
                )
            await self.store.db.execute(
                """UPDATE outbound_parts SET body=NULL, outcome=CASE
                   WHEN outcome='sending' THEN 'unknown'
                   WHEN outcome='ready' THEN 'cancelled' ELSE outcome END WHERE task_id=?""",
                (anchor,),
            )

    async def expire(self):
        now = int(time.time())
        async with self.store.transaction():
            if self.qq_recovery:
                await self.store.db.execute(
                    """DELETE FROM d13_qq_routes WHERE task_id IN
                       (SELECT id FROM inbound_tasks WHERE created<=?
                       OR phase NOT IN ('received','processing'))""",
                    (now - BODY_TTL,),
                )
            await self.store.db.execute(
                """UPDATE task_commits SET proposal=NULL WHERE proposal IS NOT NULL
                   AND task_id IN (SELECT id FROM inbound_tasks WHERE created<=?)""",
                (now - BODY_TTL,),
            )
            await self.store.db.execute(
                """UPDATE outbound_parts SET body=NULL WHERE body IS NOT NULL
                   AND task_id IN (SELECT id FROM inbound_tasks WHERE created<=?)""",
                (now - BODY_TTL,),
            )
            await self.store.db.execute(
                "UPDATE inbound_tasks SET payload=NULL WHERE payload IS NOT NULL AND created<=?",
                (now - BODY_TTL,),
            )
            await self.store.db.execute(
                """DELETE FROM inbound_tasks WHERE created<=?
                   AND (batch_id IS NULL OR batch_id IN
                   (SELECT id FROM inbound_tasks WHERE created<=?))
                   AND NOT EXISTS (SELECT 1 FROM inbound_tasks child
                       WHERE child.batch_id=inbound_tasks.id AND child.created>?)""",
                (now - KEY_TTL,) * 3,
            )
