import asyncio
import hashlib
import json
import logging
import time
from contextlib import asynccontextmanager
from datetime import datetime, timedelta, timezone
from pathlib import Path
from uuid import uuid4

import aiosqlite

from .database import SCHEMA_VERSION, migrate
from .persona.config import DEFAULT_ID
from .persona.director import TTL as DIRECTOR_TTL
from .quality import QUALITY_TTL

log = logging.getLogger(__name__)

USAGE_UPDATE = """INSERT INTO usage VALUES (?, ?, 1, ?, ?)
    ON CONFLICT(user_id, model) DO UPDATE SET requests=requests+1,
    input=input+excluded.input, output=output+excluded.output"""
SOURCE_TTL = 30 * 86400
TOOL_DIALOGUE_TTL = 30 * 60
TOOL_DIALOGUE_LIMIT = 4


def tool_day():
    return datetime.now(timezone(timedelta(hours=8))).date()


def fingerprint(*parts: str) -> str:
    digest = hashlib.sha256()
    for part in parts:
        raw = part.encode()
        digest.update(len(raw).to_bytes(8))
        digest.update(raw)
    return digest.hexdigest()


class Store:
    def __init__(self, connection: aiosqlite.Connection) -> None:
        self.db = connection
        self.lock = asyncio.Lock()
        self.last_pruned = 0

    @classmethod
    @asynccontextmanager
    async def open(cls, path: Path | str):
        async with aiosqlite.connect(path, isolation_level=None) as connection:
            try:
                await migrate(connection, path)
            except (OSError, ValueError, aiosqlite.Error) as error:
                log.error("database_load_failed", extra={"error_type": type(error).__name__})
                raise
            log.info("database_ready", extra={"database_version": SCHEMA_VERSION})
            yield cls(connection)

    async def _rows(self, sql: str, args: tuple = ()) -> list:
        async with self.lock, self.db.execute(sql, args) as cursor:
            return await cursor.fetchall()

    async def _write(self, sql: str, args: tuple = ()) -> int:
        async with self.lock, self.db.execute(sql, args) as cursor:
            return cursor.rowcount

    @asynccontextmanager
    async def transaction(self):
        async with self.lock:
            await self.db.execute("BEGIN IMMEDIATE")
            try:
                yield
                await self.db.commit()
            except BaseException:
                await self.db.rollback()
                raise

    async def generation(self, user: str) -> str:
        rows = await self._rows("SELECT revision FROM data_generation WHERE user_id=?", (user,))
        return rows[0][0] if rows else ""

    async def check_generation(self, user: str, revision: str | None) -> bool:
        if revision is None:
            return True
        async with self.db.execute(
            "SELECT revision FROM data_generation WHERE user_id=?", (user,)
        ) as cursor:
            row = await cursor.fetchone()
        return revision == (row[0] if row else "")

    async def bump_generation(self, user: str) -> None:
        await self.db.execute(
            "INSERT INTO data_generation VALUES (?,?) ON CONFLICT(user_id) DO UPDATE SET revision=excluded.revision",
            (user, uuid4().hex),
        )

    async def model_consent(self, user: str, scope: str) -> bool:
        return bool(
            await self._rows(
                "SELECT 1 FROM model_consent WHERE user_id=? AND scope=?", (user, scope)
            )
        )

    async def grant_model_consent(self, user: str, scope: str) -> None:
        await self._write(
            "INSERT OR IGNORE INTO model_consent SELECT id,? FROM users WHERE id=? AND consent=1 AND state<>'blocked'",
            (scope, user),
        )

    async def retract_model_consent(self, user: str, scope: str | None = None) -> None:
        async with self.transaction():
            changed = await self.db.execute(
                "DELETE FROM model_consent WHERE user_id=? AND (? IS NULL OR scope=?)",
                (user, scope, scope),
            )
            await self.db.execute(
                "DELETE FROM dw_subscriptions WHERE scope=? AND (? IS NULL OR endpoint=?)",
                (user, scope, scope),
            )
            if changed.rowcount:
                await self.bump_generation(user)

    async def prune_events(self, user: str, persona: str) -> None:
        await self.db.execute(
            """WITH RECURSIVE scope(id,turn_id) AS (
                   SELECT id,turn_id FROM conversation_events WHERE user_id=? AND persona_id=?
               ), live(id) AS (
                   SELECT event_id FROM turns JOIN scope ON scope.id=turns.event_id
                   UNION SELECT event_id FROM memory_sources JOIN scope ON scope.id=memory_sources.event_id
                   UNION SELECT event_id FROM plot_chat_evidence JOIN scope ON scope.id=plot_chat_evidence.event_id
                   UNION SELECT event_id FROM director_sources JOIN scope ON scope.id=director_sources.event_id
                   UNION SELECT event_id FROM plot_beliefs JOIN scope ON scope.id=plot_beliefs.event_id
                   UNION SELECT event_id FROM tool_source_sets JOIN scope ON scope.id=tool_source_sets.event_id
                   UNION SELECT event_id FROM tool_dialogue JOIN scope ON scope.id=tool_dialogue.event_id
                   UNION SELECT scope.id FROM scope JOIN narrative_state ns ON ns.evidence_turn=scope.turn_id
                   UNION SELECT h.prior_id FROM turn_history_inputs h JOIN live ON h.event_id=live.id
               )
               DELETE FROM conversation_events WHERE id IN (SELECT id FROM scope)
               AND id NOT IN (SELECT id FROM live)""",
            (user, persona),
        )

    async def source_event(self, user: str, persona: str, version: int, origin: str = "") -> str:
        event = uuid4().hex
        await self.db.execute(
            "INSERT INTO conversation_events (id,user_id,persona_id,persona_version,created,origin_hash) VALUES (?,?,?,?,?,?)",
            (
                event,
                user,
                persona,
                version,
                int(time.time()),
                fingerprint(origin) if origin else "",
            ),
        )
        return event

    async def expire_quality(self) -> None:
        await self._write(
            "DELETE FROM quality_turns WHERE created<=?", (int(time.time()) - QUALITY_TTL,)
        )

    async def expire_tool_dialogue(self) -> None:
        now = int(time.time())
        async with self.transaction():
            async with self.db.execute(
                "SELECT DISTINCT user_id,persona_id FROM tool_dialogue "
                "JOIN conversation_events ON id=event_id WHERE expires<=?",
                (now,),
            ) as cursor:
                expired = await cursor.fetchall()
            await self.db.execute("DELETE FROM tool_dialogue WHERE expires<=?", (now,))
            for user, persona in expired:
                await self.prune_events(user, persona)

    async def claim(self, keys: list[str]) -> list[bool]:
        now = int(time.time())
        claimed = []
        async with self.transaction():
            if now - self.last_pruned >= 3600:
                await self.db.execute("DELETE FROM seen WHERE expires <= ?", (now,))
                await self.db.execute(
                    "DELETE FROM quality_turns WHERE created<=?", (now - QUALITY_TTL,)
                )
                async with self.db.execute(
                    "SELECT user_id,persona_id FROM memory_items WHERE pinned=0 AND expires<=? "
                    "UNION SELECT user_id,persona_id FROM tool_source_sets "
                    "JOIN conversation_events ON id=event_id WHERE expires<=?",
                    (now, now),
                ) as cursor:
                    expired = await cursor.fetchall()
                await self.db.execute(
                    "DELETE FROM memory_items WHERE pinned=0 AND expires<=?", (now,)
                )
                await self.db.execute(
                    "DELETE FROM narrative_state WHERE expires>0 AND expires<=?", (now,)
                )
                await self.db.execute("DELETE FROM tool_source_sets WHERE expires<=?", (now,))
                cutoff = (tool_day() - timedelta(days=14)).isoformat()
                await self.db.execute("DELETE FROM search_sessions WHERE expires<=?", (now,))
                for table in ("tool_daily", "web_daily", "network_daily"):
                    await self.db.execute(f"DELETE FROM {table} WHERE day<?", (cutoff,))
                for user, persona in expired:
                    await self.prune_events(user, persona)
            for key in keys:
                async with self.db.execute(
                    "INSERT OR IGNORE INTO seen VALUES (?, ?)", (key, now + 7 * 86400)
                ) as result:
                    claimed.append(result.rowcount == 1)
        if now - self.last_pruned >= 3600:
            self.last_pruned = now
        return claimed

    async def register(self, user: str) -> None:
        await self._write(
            "INSERT OR IGNORE INTO users (id, created) VALUES (?, ?)",
            (user, int(time.time())),
        )

    async def tool_preferences(self, user: str) -> tuple[bool, str]:
        rows = await self._rows(
            "SELECT auto_web,timezone FROM tool_preferences WHERE user_id=?", (user,)
        )
        return (bool(rows[0][0]), rows[0][1]) if rows else (True, "Asia/Shanghai")

    async def set_tool_preferences(self, user: str, *, auto=None, zone=None) -> None:
        async with self.transaction():
            async with self.db.execute("SELECT consent FROM users WHERE id=?", (user,)) as rows:
                actor = await rows.fetchone()
            if actor and actor[0]:
                await self.db.execute(
                    "INSERT INTO tool_preferences VALUES (?,coalesce(?,1),coalesce(?,'Asia/Shanghai')) "
                    "ON CONFLICT(user_id) DO UPDATE SET auto_web=coalesce(?,auto_web),timezone=coalesce(?,timezone)",
                    (user, auto, zone, auto, zone),
                )

    async def reserve_web(
        self, user: str, user_limit: int, global_limit: int, *, revision: str | None = None
    ) -> bool:
        scopes = ((f"user:{user}", user_limit), ("global", global_limit))
        day = tool_day().isoformat()
        async with self.transaction():
            if not await self.check_generation(user, revision):
                return False
            for scope, limit in scopes:
                async with self.db.execute(
                    "SELECT used FROM web_daily WHERE day=? AND scope=?", (day, scope)
                ) as rows:
                    row = await rows.fetchone()
                if row and row[0] >= limit:
                    return False
            await self.db.executemany(
                "INSERT INTO web_daily VALUES (?,?,1) ON CONFLICT(day,scope) DO UPDATE SET used=used+1",
                [(day, scope) for scope, _ in scopes],
            )
        return True

    async def count_tool(
        self, user: str, name: str, error: str | None, elapsed: int, sources: int = 0
    ) -> None:
        async with self.transaction():
            async with self.db.execute("SELECT consent FROM users WHERE id=?", (user,)) as rows:
                actor = await rows.fetchone()
            scopes = ("global", f"user:{user}") if actor and actor[0] else ("global",)
            await self.db.executemany(
                "INSERT INTO tool_daily VALUES (?,?,?,1,?,?,?,?,?) ON CONFLICT(day,scope,tool) "
                "DO UPDATE SET calls=calls+1,failed=failed+excluded.failed,elapsed_ms=elapsed_ms+excluded.elapsed_ms,"
                "timeouts=timeouts+excluded.timeouts,denied=denied+excluded.denied,sources=sources+excluded.sources",
                [
                    (
                        tool_day().isoformat(),
                        scope,
                        name,
                        int(bool(error)),
                        elapsed,
                        int(error in {"timeout", "turn_timeout"}),
                        int(error in {"denied", "privacy_or_permission", "protected_content"}),
                        sources,
                    )
                    for scope in scopes
                ],
            )

    async def tool_report(self) -> str:
        today = tool_day().isoformat()
        stats = await self._rows(
            "SELECT tool,calls,failed,elapsed_ms,timeouts,denied,sources FROM tool_daily "
            "WHERE day=? AND scope='global' ORDER BY tool",
            (today,),
        )
        quotas = await self._rows(
            "SELECT used FROM web_daily WHERE day=? AND scope='global'", (today,)
        )
        lines = [f"今天联网调用 {quotas[0][0] if quotas else 0}"]
        lines.extend(
            f"{tool} {calls} 次 · 成功 {calls - failed} · 失败 {failed} · 均耗时 {ms // calls} ms · 超时 {timeouts} · 拒绝 {denied} · 来源 {sources}"
            for tool, calls, failed, ms, timeouts, denied, sources in stats
        )
        return "\n".join(lines)

    async def latest_tool_sources(self, user: str, persona: str) -> tuple[str, list]:
        rows = await self._rows(
            "SELECT e.id,s.source_json FROM tool_source_sets s JOIN conversation_events e ON e.id=s.event_id "
            "WHERE e.user_id=? AND e.persona_id=? AND s.expires>? ORDER BY e.created DESC,e.rowid DESC LIMIT 1",
            (user, persona, int(time.time())),
        )
        return (rows[0][0], json.loads(rows[0][1])) if rows else ("", [])

    async def search_session(self, user, persona):
        rows = await self._rows(
            "SELECT entity,query,sources FROM search_sessions WHERE user_id=? AND persona_id=? AND expires>?",
            (user, persona, int(time.time())),
        )
        return (rows[0][0], rows[0][1], tuple(json.loads(rows[0][2]))) if rows else None

    async def clear_search_session(self, user, persona, revision, *, drop_dialogue=False):
        async with self.transaction():
            if await self.check_generation(user, revision):
                await self.db.execute(
                    "DELETE FROM search_sessions WHERE user_id=? AND persona_id=?", (user, persona)
                )
                if drop_dialogue:
                    await self.db.execute(
                        "DELETE FROM tool_dialogue WHERE event_id IN "
                        "(SELECT id FROM conversation_events WHERE user_id=? AND persona_id=?)",
                        (user, persona),
                    )
                    await self.prune_events(user, persona)

    async def save_search_session(self, user, persona, revision, entity, query, sources, ttl):
        now = int(time.time())
        async with self.transaction():
            if not await self.check_generation(user, revision):
                return
            await self.db.execute(
                "INSERT INTO search_sessions SELECT id,?,?,?,?,?,? FROM users "
                "WHERE id=? AND consent=1 AND state<>'blocked' ON CONFLICT(user_id,persona_id) "
                "DO UPDATE SET entity=excluded.entity,query=excluded.query,sources=excluded.sources,"
                "updated=excluded.updated,expires=excluded.expires",
                (persona, entity, query, json.dumps(sources), now, now + ttl, user),
            )

    async def reserve_network(self, user, revision, provider, operation, price, cap, request_cap):
        day = tool_day().isoformat()
        async with self.transaction():
            if not await self.check_generation(user, revision):
                return None
            async with self.db.execute(
                "SELECT coalesce(sum(attempts),0),coalesce(sum(cost),0) FROM network_daily "
                "WHERE day=? AND scope='global'",
                (day,),
            ) as rows:
                attempts, cost = await rows.fetchone()
            if attempts >= request_cap or (price and cost + price > cap):
                return None
            await self.db.executemany(
                "INSERT INTO network_daily VALUES (?,?,?,?,1,0,0,1,?,0,0,0) "
                "ON CONFLICT(day,scope,provider,operation) DO UPDATE SET "
                "attempts=attempts+1,unknown=unknown+1,cost=cost+excluded.cost",
                [(day, scope, provider, operation, price) for scope in ("global", f"user:{user}")],
            )
        return day

    async def settle_network(
        self, day, user, provider, operation, status, success, price, elapsed, usage=(0, 0)
    ):
        uncertain = status == "unknown"
        async with self.transaction():
            await self.db.executemany(
                "UPDATE network_daily SET succeeded=succeeded+?,failed=failed+?,unknown=unknown-?,"
                "cost=cost-?,elapsed_ms=elapsed_ms+?,input_tokens=input_tokens+?,output_tokens=output_tokens+? "
                "WHERE day=? AND scope=? AND provider=? AND operation=?",
                [
                    (
                        int(success),
                        int(not success and not uncertain),
                        int(not uncertain),
                        price if status == "free" else 0,
                        elapsed,
                        *usage,
                        day,
                        scope,
                        provider,
                        operation,
                    )
                    for scope in ("global", f"user:{user}")
                ],
            )

    async def network_report(self):
        rows = await self._rows(
            "SELECT provider,operation,attempts,succeeded,failed,unknown,cost,elapsed_ms,input_tokens,output_tokens "
            "FROM network_daily WHERE day=? AND scope='global' ORDER BY provider,operation",
            (tool_day().isoformat(),),
        )
        return "\n".join(
            f"{name}/{operation} {calls} 次 · 成功 {ok} · 失败 {failed} · 未确认 {unknown} · "
            f"预计 USD {cost / 1_000_000:.6f} · {elapsed} ms · Token {tokens_in}/{tokens_out}"
            for name, operation, calls, ok, failed, unknown, cost, elapsed, tokens_in, tokens_out in rows
        )

    async def model_cost_today(self) -> int:
        rows = await self._rows(
            "SELECT cost FROM model_daily WHERE day=? AND scope='global'",
            (tool_day().isoformat(),),
        )
        return rows[0][0] if rows else 0

    async def user(self, user: str) -> tuple[str, bool]:
        rows = await self._rows("SELECT state, consent FROM users WHERE id=?", (user,))
        return (rows[0][0], bool(rows[0][1])) if rows else ("pending", False)

    async def set_state(self, user: str, state: str) -> bool:
        async with self.transaction():
            async with self.db.execute("SELECT state FROM users WHERE id=?", (user,)) as cursor:
                old = await cursor.fetchone()
            if not old:
                return False
            if old[0] != state:
                await self.db.execute("UPDATE users SET state=? WHERE id=?", (state, user))
                if "blocked" in (old[0], state):
                    await self.bump_generation(user)
            return True

    async def notice_seen(self, user: str) -> bool:
        rows = await self._rows("SELECT notice FROM users WHERE id=?", (user,))
        return bool(rows and rows[0][0])

    async def mark_notice(self, user: str) -> None:
        await self._write("UPDATE users SET notice=1 WHERE id=?", (user,))

    async def consent(self, user: str) -> None:
        await self._write("UPDATE users SET consent=1 WHERE id=?", (user,))

    async def users(self, offset: int) -> list[tuple[str, str]]:
        return await self._rows(
            "SELECT id, state FROM users ORDER BY created DESC, id LIMIT 11 OFFSET ?", (offset,)
        )

    async def selected_persona(self, user: str) -> str:
        rows = await self._rows("SELECT persona_id FROM persona_selection WHERE user_id=?", (user,))
        return rows[0][0] if rows else DEFAULT_ID

    async def select_persona(self, user: str, persona_id: str) -> None:
        await self._write(
            "INSERT INTO persona_selection VALUES (?, ?) "
            "ON CONFLICT (user_id) DO UPDATE SET persona_id=excluded.persona_id",
            (user, persona_id),
        )

    async def conversation_profile(self, persona: str) -> str | None:
        rows = await self._rows(
            "SELECT configuration FROM conversation_profiles WHERE persona_id=?", (persona,)
        )
        return rows[0][0] if rows else None

    async def conversation_pilot(self, user: str, persona: str) -> bool:
        return bool(
            await self._rows(
                "SELECT 1 FROM conversation_pilots WHERE persona_id=? AND user_id=?",
                (persona, user),
            )
        )

    async def set_conversation_profile(self, persona: str, config: str, audit: str = "") -> None:
        async with self.transaction():
            await self.db.execute(
                "INSERT INTO conversation_profiles VALUES (?,?,?) ON CONFLICT(persona_id) "
                "DO UPDATE SET configuration=excluded.configuration,updated=excluded.updated",
                (persona, config, int(time.time())),
            )
            if audit:
                await self.db.execute(
                    "INSERT INTO admin_audit (action,target,ok,created) VALUES (?,?,1,?)",
                    ("conversation_engine", audit, int(time.time())),
                )

    async def set_conversation_pilot(
        self, user: str, persona: str, enabled: bool, audit: str = ""
    ) -> None:
        async with self.transaction():
            await self.db.execute(
                "INSERT OR IGNORE INTO conversation_pilots VALUES (?,?)"
                if enabled
                else "DELETE FROM conversation_pilots WHERE persona_id=? AND user_id=?",
                (persona, user),
            )
            if not enabled:
                await self.bump_generation(user)
            if audit:
                await self.db.execute(
                    "INSERT INTO admin_audit (action,target,ok,created) VALUES (?,?,1,?)",
                    ("conversation_pilot", audit, int(time.time())),
                )

    async def persona_availability(self) -> dict[str, bool]:
        rows = await self._rows("SELECT persona_id, enabled FROM persona_availability")
        return {persona_id: bool(enabled) for persona_id, enabled in rows}

    async def set_persona_availability(self, persona_id: str, enabled: bool) -> None:
        await self._write(
            "INSERT INTO persona_availability VALUES (?, ?) "
            "ON CONFLICT (persona_id) DO UPDATE SET enabled=excluded.enabled",
            (persona_id, enabled),
        )

    async def persona_grants(self, user: str) -> set[str]:
        return {
            role
            for (role,) in await self._rows(
                "SELECT persona_id FROM persona_grants WHERE user_id=?", (user,)
            )
        }

    async def grant_persona(self, user: str, persona: str, grant: bool) -> bool:
        async with self.transaction():
            async with self.db.execute("SELECT 1 FROM users WHERE id=?", (user,)) as rows:
                if not await rows.fetchone():
                    return False
            await self.db.execute(
                "INSERT OR IGNORE INTO persona_grants VALUES (?,?)"
                if grant
                else "DELETE FROM persona_grants WHERE user_id=? AND persona_id=?",
                (user, persona),
            )
            await self.bump_generation(user)
            return True

    async def latest_plot_claims(self, user: str, persona: str) -> set[str]:
        return {
            key
            for (key,) in await self._rows(
                "SELECT p.clue_id FROM plot_chat_evidence p JOIN conversation_events e ON e.id=p.event_id "
                "WHERE e.user_id=? AND e.persona_id=? AND e.turn_id="
                "(SELECT id FROM turns WHERE user_id=? AND persona_id=? ORDER BY id DESC LIMIT 1)",
                (user, persona, user, persona),
            )
        }

    async def retract_plot(self, user: str, persona: str, keys: set[str]) -> None:
        async with self.transaction():
            for key in keys:
                await self.db.execute(
                    "DELETE FROM plot_chat_evidence WHERE clue_id=? AND event_id IN "
                    "(SELECT id FROM conversation_events WHERE user_id=? AND persona_id=?)",
                    (key, user, persona),
                )
                await self.db.execute(
                    "DELETE FROM plot_beliefs WHERE user_id=? AND persona_id=? AND clue_id=?",
                    (user, persona, key),
                )
            await self.bump_generation(user)
            await self.prune_events(user, persona)

    async def history(
        self, user: str, limit: int, *, persona_id: str = DEFAULT_ID
    ) -> list[tuple[int, str, str]]:
        rows = await self._rows(
            "SELECT id, question, answer FROM turns "
            "WHERE user_id=? AND persona_id=? ORDER BY id DESC LIMIT ?",
            (user, persona_id, limit),
        )
        return rows[::-1]

    async def history_with_times(
        self, user: str, limit: int, *, persona_id: str = DEFAULT_ID
    ) -> list[tuple[int, str, str, int | None, str]]:
        """Return history plus the best trustworthy time for each turn.

        The channel receive time is preferred when an ``inbound_tasks`` row can
        be matched to the recorded event via ``fingerprint(message_key)``. The
        fallback is ``conversation_events.created``, which is written when the
        turn is committed (normally just after generation). A missing or
        non-positive time stays ``None``; callers must not invent a date.
        """
        rows = await self._rows(
            "SELECT t.id,t.question,t.answer,e.created,e.origin_hash "
            "FROM turns t LEFT JOIN conversation_events e ON e.id=t.event_id "
            "WHERE t.user_id=? AND t.persona_id=? ORDER BY t.id DESC LIMIT ?",
            (user, persona_id, limit),
        )
        if not rows:
            return []
        received: dict[str, int] = {}
        known = [row[3] for row in rows if row[3] and row[3] > 0]
        if known and any(row[4] for row in rows):
            low = min(known) - 2 * 86400
            high = max(known) + 2 * 86400
            try:
                tasks = await self._rows(
                    "SELECT message_key,created FROM inbound_tasks "
                    "WHERE user_scope=? AND created BETWEEN ? AND ?",
                    (user, low, high),
                )
            except aiosqlite.Error as error:
                log.debug("history_times_unavailable", extra={"error_type": type(error).__name__})
                tasks = []
            for key, created in tasks:
                received[fingerprint(key)] = created
        result = []
        for turn_id, question, answer, created, origin in rows:
            matched = bool(origin and origin in received)
            value = received[origin] if matched else created
            result.append(
                (
                    turn_id,
                    question,
                    answer,
                    value if value and value > 0 else None,
                    "inbound" if matched else "event",
                )
            )
        return result[::-1]

    async def recent_tool_dialogue(self, user: str, persona: str, *, referring: bool):
        # Only the next ordinary turn gets automatic carry-over. Subsequent replies need a reference.
        return await self._rows(
            """SELECT d.question,d.answer,d.expires FROM tool_dialogue d
            JOIN conversation_events e ON e.id=d.event_id
            WHERE e.user_id=? AND e.persona_id=? AND d.expires>?
              AND NOT EXISTS (
                  SELECT 1 FROM tool_dialogue root
                  JOIN conversation_events start ON start.id=root.event_id
                  WHERE start.user_id=e.user_id AND start.persona_id=e.persona_id AND root.direct=1
                    AND (start.created,start.rowid)>(e.created,e.rowid)
              )
              AND (? OR (d.direct=1 AND NOT EXISTS (
                  SELECT 1 FROM conversation_events later WHERE later.user_id=e.user_id
                    AND later.persona_id=e.persona_id AND (later.created,later.rowid)>(e.created,e.rowid)
                    AND (later.turn_id IS NOT NULL OR EXISTS (
                         SELECT 1 FROM tool_dialogue newer WHERE newer.event_id=later.id
                    ))
              )))
            ORDER BY e.created DESC,e.rowid DESC LIMIT ?""",
            (user, persona, int(time.time()), referring, TOOL_DIALOGUE_LIMIT),
        )

    async def archive_window(self, user: str, persona: str, keep: int, limit: int):
        rows = await self._rows(
            """SELECT t.id,t.question,t.answer,coalesce(p.user_offset,0),coalesce(p.character_offset,0)
            FROM turns t LEFT JOIN archive_progress p ON p.event_id=t.event_id
            WHERE t.user_id=? AND t.persona_id=? AND t.id<(
                SELECT id FROM turns WHERE user_id=? AND persona_id=? ORDER BY id DESC LIMIT 1 OFFSET ?
            ) ORDER BY t.id LIMIT ?""",
            (user, persona, user, persona, keep - 1, limit),
        )
        return rows

    async def memory(self, user: str, *, persona_id: str = DEFAULT_ID) -> tuple[str, str]:
        rows = await self._rows(
            "SELECT summary, preferences FROM memory WHERE user_id=? AND persona_id=?",
            (user, persona_id),
        )
        return rows[0] if rows else ("", "")

    async def persona_state(self, user: str, persona_id: str) -> tuple[int, str] | None:
        rows = await self._rows(
            "SELECT persona_version, state_json FROM persona_state WHERE user_id=? AND persona_id=?",
            (user, persona_id),
        )
        return rows[0] if rows else None

    async def narrative(self, user: str, persona: str) -> tuple[int, str, int, int] | None:
        rows = await self._rows(
            "SELECT persona_version,content,expires,last_turn FROM narrative_state WHERE user_id=? AND persona_id=?",
            (user, persona),
        )
        return rows[0] if rows else None

    async def turns_since(self, user: str, persona: str, after: int) -> int:
        rows = await self._rows(
            "SELECT count(*) FROM turns WHERE user_id=? AND persona_id=? AND id>?",
            (user, persona, after),
        )
        return rows[0][0]

    async def save_turn(
        self,
        user: str,
        question: str,
        answer: str,
        *,
        persona_id: str = DEFAULT_ID,
        persona_version: int = 1,
    ) -> None:
        async with self.transaction():
            await self._insert_turn(user, question, answer, persona_id, persona_version)

    async def _insert_turn(
        self,
        user: str,
        question: str,
        answer: str,
        persona_id: str,
        persona_version: int,
        origin: str = "",
    ) -> tuple[int, str]:
        event = await self.source_event(user, persona_id, persona_version, origin)
        async with self.db.execute(
            "INSERT INTO turns (user_id,persona_id,persona_version,question,answer,event_id) VALUES (?,?,?,?,?,?)",
            (user, persona_id, persona_version, question, answer, event),
        ) as result:
            turn_id = result.lastrowid
        await self.db.execute(
            "UPDATE conversation_events SET turn_id=? WHERE id=?", (turn_id, event)
        )
        return turn_id, event

    async def record_chat(
        self,
        user: str,
        persona_id: str,
        persona_version: int,
        question: str,
        answer: str,
        usage: tuple[str, int, int] | None,
        *,
        state_json: str | None = None,
        narrative_attempt: bool = False,
        clear_numeric: bool = False,
        note: tuple[str, int] | None = None,
        revision: str | None = None,
        origin: str = "",
        memory_inputs: tuple[int, ...] = (),
        history_inputs: tuple[int, ...] = (),
        plot_belief: tuple[str, str, str, str] | None = None,
        plot_observation: tuple[str, str] | None = None,
        quality: tuple[str, str, str] | None = None,
        quality_capture: tuple[dict, list[int]] | None = None,
        director_updates: list[tuple] | None = None,
        director_context: bool = False,
        tool_sources: tuple[tuple[str, str, int, str | None, str, int], ...] = (),
        external: bool = False,
        prior_tool_expiry: int | None = None,
    ) -> bool:
        async with self.transaction():
            async with self.db.execute(
                "SELECT state, consent FROM users WHERE id=?", (user,)
            ) as rows:
                actor = await rows.fetchone()
            if not actor or actor[0] == "blocked" or not actor[1]:
                return False
            if not await self.check_generation(user, revision):
                return False
            if origin and answer:
                async with self.db.execute(
                    "SELECT c.committed FROM task_commits c JOIN inbound_tasks t ON t.id=c.task_id "
                    "WHERE t.message_key=? AND t.user_scope=?",
                    (origin, user),
                ) as cursor:
                    committed = await cursor.fetchone()
                if committed and committed[0]:
                    return True
                if committed:
                    await self.db.execute(
                        "UPDATE task_commits SET proposal=NULL,committed=1 WHERE task_id="
                        "(SELECT id FROM inbound_tasks WHERE message_key=? AND user_scope=?)",
                        (origin, user),
                    )
            if usage:
                await self.db.execute(USAGE_UPDATE, (user, *usage))
            if not answer:
                return False
            temporary = external or prior_tool_expiry is not None
            if temporary:
                event = await self.source_event(user, persona_id, persona_version, origin)
            else:
                turn_id, event = await self._insert_turn(
                    user, question, answer, persona_id, persona_version, origin
                )
            if tool_sources:
                await self.db.execute(
                    "INSERT INTO tool_source_sets VALUES (?,?,?)",
                    (
                        event,
                        json.dumps(tool_sources, ensure_ascii=False),
                        int(time.time()) + SOURCE_TTL,
                    ),
                )
            if quality and usage:
                await self.db.execute(
                    "INSERT OR IGNORE INTO quality_turns SELECT ?,user_id,?,?,?,?,?,?,? "
                    "FROM quality_permission WHERE user_id=? AND enabled_at<=? AND ? > ?",
                    (
                        event,
                        persona_id,
                        persona_version,
                        quality[2],
                        usage[0],
                        quality_capture[0]["generated_at"] if quality_capture else int(time.time()),
                        quality[0],
                        quality[1],
                        user,
                        quality_capture[0]["generated_at"] if quality_capture else int(time.time()),
                        quality_capture[0]["generated_at"] if quality_capture else int(time.time()),
                        int(time.time()) - QUALITY_TTL,
                    ),
                )
                if quality_capture:
                    await self.db.execute(
                        "INSERT OR IGNORE INTO quality_capture SELECT event_id,?,? "
                        "FROM quality_turns WHERE event_id=?",
                        (
                            *(json.dumps(value, ensure_ascii=False) for value in quality_capture),
                            event,
                        ),
                    )
            if plot_observation:
                await self.db.execute(
                    "INSERT INTO plot_chat_evidence SELECT ?,?,? WHERE NOT EXISTS ("
                    "SELECT 1 FROM plot_chat_evidence p JOIN conversation_events e ON e.id=p.event_id "
                    "WHERE e.user_id=? AND e.persona_id=? AND p.clue_id=? AND p.revision=?)",
                    (event, *plot_observation, user, persona_id, *plot_observation),
                )
            if temporary:
                now = int(time.time())
                expiry = now + TOOL_DIALOGUE_TTL if external else prior_tool_expiry
                if expiry > now:
                    await self.db.execute(
                        "INSERT INTO tool_dialogue VALUES (?,?,?,?,?)",
                        (event, question[:800], answer[:1600], expiry, int(external)),
                    )
                    await self.db.execute(
                        "DELETE FROM tool_dialogue WHERE event_id IN ("
                        "SELECT d.event_id FROM tool_dialogue d JOIN conversation_events e ON e.id=d.event_id "
                        "WHERE e.user_id=? AND e.persona_id=? ORDER BY e.created DESC,e.rowid DESC LIMIT -1 OFFSET ?)",
                        (user, persona_id, TOOL_DIALOGUE_LIMIT),
                    )
                await self.prune_events(user, persona_id)
                return True
            if director_context:
                await self.db.execute(
                    "INSERT OR IGNORE INTO turn_history_inputs SELECT ?,s.event_id FROM director_sources s "
                    "JOIN director_state d USING(user_id,persona_id,category,slot) "
                    "WHERE s.user_id=? AND s.persona_id=? AND d.expires>?",
                    (event, user, persona_id, int(time.time())),
                )
            for category, slot, status, content in director_updates or ():
                now = int(time.time())
                key = (user, persona_id, category, slot)
                await self.db.execute(
                    "INSERT INTO director_state VALUES (?,?,?,?,?,?,?,?,?) "
                    "ON CONFLICT(user_id,persona_id,category,slot) DO UPDATE SET "
                    "status=excluded.status,content=excluded.content,version=excluded.version,"
                    "updated=excluded.updated,expires=excluded.expires",
                    (*key, status, content, persona_version, now, now + DIRECTOR_TTL),
                )
                await self.db.execute(
                    "INSERT OR IGNORE INTO director_sources VALUES (?,?,?,?,?)", (*key, event)
                )
            for identifier in memory_inputs:
                await self.db.execute(
                    "INSERT OR IGNORE INTO turn_memory_inputs SELECT ?,id FROM memory_items "
                    "WHERE id=? AND user_id=? AND persona_id=?",
                    (event, identifier, user, persona_id),
                )
            for identifier in history_inputs:
                await self.db.execute(
                    "INSERT OR IGNORE INTO turn_history_inputs SELECT ?,id FROM conversation_events "
                    "WHERE turn_id=? AND user_id=? AND persona_id=?",
                    (event, identifier, user, persona_id),
                )

            if plot_belief:
                await self.db.execute(
                    "INSERT INTO plot_beliefs VALUES (?,?,?,?,?,?,?) ON CONFLICT(user_id,persona_id,clue_id) "
                    "DO UPDATE SET revision=excluded.revision,label=excluded.label,content=excluded.content,event_id=excluded.event_id",
                    (user, persona_id, *plot_belief, event),
                )
            if state_json is not None:
                await self.db.execute(
                    "INSERT INTO persona_state VALUES (?, ?, ?, ?) "
                    "ON CONFLICT (user_id, persona_id) DO UPDATE SET "
                    "persona_version=excluded.persona_version, state_json=excluded.state_json",
                    (user, persona_id, persona_version, state_json),
                )
            if clear_numeric:
                await self.db.execute(
                    "DELETE FROM persona_state WHERE user_id=? AND persona_id=?",
                    (user, persona_id),
                )
            if narrative_attempt:
                content, expiry = note or ("", 0)
                await self.db.execute(
                    "INSERT INTO narrative_state VALUES (?,?,?,?,?,?,?) "
                    "ON CONFLICT(user_id,persona_id) DO UPDATE SET last_turn=excluded.last_turn, "
                    "persona_version=excluded.persona_version, "
                    "evidence_turn=CASE WHEN excluded.content<>'' THEN excluded.evidence_turn "
                    "WHEN narrative_state.persona_version=excluded.persona_version THEN narrative_state.evidence_turn ELSE NULL END, "
                    "content=CASE WHEN excluded.content<>'' THEN excluded.content "
                    "WHEN narrative_state.persona_version=excluded.persona_version THEN narrative_state.content ELSE '' END, "
                    "expires=CASE WHEN excluded.content<>'' THEN excluded.expires "
                    "WHEN narrative_state.persona_version=excluded.persona_version THEN narrative_state.expires ELSE 0 END",
                    (
                        user,
                        persona_id,
                        persona_version,
                        content,
                        expiry,
                        turn_id,
                        turn_id if note else None,
                    ),
                )
            await self.prune_events(user, persona_id)
            return True

    async def compress(
        self,
        user: str,
        last_id: int,
        summary: str,
        preferences: str,
        *,
        persona_id: str = DEFAULT_ID,
        persona_version: int = 1,
    ) -> None:
        async with self.transaction():
            await self.db.execute(
                "INSERT INTO memory VALUES (?, ?, ?, ?, ?) "
                "ON CONFLICT (user_id, persona_id) DO UPDATE SET "
                "persona_version=excluded.persona_version, summary=excluded.summary, "
                "preferences=excluded.preferences",
                (user, persona_id, persona_version, summary, preferences),
            )
            await self.db.execute(
                "DELETE FROM turns WHERE user_id=? AND persona_id=? AND id<=?",
                (user, persona_id, last_id),
            )

    async def reset(self, user: str, *, persona_id: str = DEFAULT_ID, forget: bool = False) -> None:
        async with self.transaction():
            await self.bump_generation(user)
            if not forget:
                await self.db.execute(
                    "DELETE FROM tool_dialogue WHERE event_id IN "
                    "(SELECT id FROM conversation_events WHERE user_id=? AND persona_id=?)",
                    (user, persona_id),
                )
                await self.db.execute(
                    "DELETE FROM search_sessions WHERE user_id=? AND persona_id=?",
                    (user, persona_id),
                )
                await self.db.execute(
                    "DELETE FROM archive_progress WHERE event_id IN "
                    "(SELECT event_id FROM turns WHERE user_id=? AND persona_id=?)",
                    (user, persona_id),
                )
                await self.db.execute(
                    "DELETE FROM turns WHERE user_id=? AND persona_id=?", (user, persona_id)
                )
                await self.db.execute(
                    "DELETE FROM memory_items WHERE user_id=? AND persona_id=? AND kind='work'",
                    (user, persona_id),
                )
                for table in ("narrative_state", "archive_retry", "plot_beliefs"):
                    await self.db.execute(
                        f"DELETE FROM {table} WHERE user_id=? AND persona_id=?", (user, persona_id)
                    )
                await self.prune_events(user, persona_id)
                return
            for table in (
                "quality_permission",
                "model_consent",
                "conversation_pilots",
                "tool_preferences",
                "search_sessions",
                "director_state",
                "conversation_events",
                "plot_evidence",
                "plot_discoveries",
                "plot_beliefs",
                "turns",
                "memory",
                "memory_items",
                "usage",
                "persona_selection",
                "persona_state",
                "narrative_state",
                "archive_retry",
            ):
                await self.db.execute(f"DELETE FROM {table} WHERE user_id=?", (user,))
            await self.db.execute("DELETE FROM model_daily WHERE scope=?", (f"user:{user}",))
            for table in ("tool_daily", "web_daily", "network_daily"):
                await self.db.execute(f"DELETE FROM {table} WHERE scope=?", (f"user:{user}",))
            await self.db.execute("UPDATE users SET consent=0, notice=0 WHERE id=?", (user,))

    async def reserve_model(
        self,
        day: str,
        user: str,
        tokens: int,
        cost: int,
        global_limits: tuple[int, int, int],
        user_limits: tuple[int, int],
        discard_before: str,
        *,
        meter: tuple[str, ...] | None = None,
    ) -> bool:
        async with self.transaction():
            async with self.db.execute(
                "SELECT 1 FROM d17_model_attempts WHERE day=? AND state='overrun' LIMIT 1",
                (day,),
            ) as attempts:
                if await attempts.fetchone():
                    return False
            for scope, limits in (
                ("global", global_limits),
                (f"user:{user}", (*user_limits, 0)),
            ):
                async with self.db.execute(
                    "SELECT requests, tokens, cost FROM model_daily WHERE day=? AND scope=?",
                    (day, scope),
                ) as rows:
                    existing = await rows.fetchone()
                if any(
                    limit and previous + increment > limit
                    for limit, previous, increment in zip(
                        limits, existing or (0, 0, 0), (1, tokens, cost), strict=True
                    )
                ):
                    return False
            await self.db.executemany(
                "INSERT INTO model_daily VALUES (?, ?, 1, ?, ?) "
                "ON CONFLICT(day, scope) DO UPDATE SET requests=requests+1, "
                "tokens=tokens+excluded.tokens, cost=cost+excluded.cost",
                [(day, scope, tokens, cost) for scope in ("global", f"user:{user}")],
            )
            await self.db.execute("DELETE FROM model_daily WHERE day < ?", (discard_before,))
            if meter:
                identifier, persona, provider, model, profile, *policy = meter
                purpose, currency = policy or (provider, "USD")
                await self.db.execute(
                    "INSERT INTO d13_model_meter (id,persona,day,reserved) VALUES (?,?,?,?)",
                    (identifier, persona, day, cost),
                )
                await self.db.execute(
                    "INSERT INTO d14_model_labels(id,provider,model,started) VALUES (?,?,?,?)",
                    (identifier, provider, model, time.time_ns()),
                )
                await self.db.execute(
                    "INSERT INTO d15_model_usage(id,profile_id) VALUES (?,?)", (identifier, profile)
                )
                await self.db.execute(
                    "INSERT INTO d17_model_attempts VALUES(?,?,?,?,'reserved',NULL)",
                    (identifier, day, purpose, currency),
                )
                await self.db.execute(
                    "INSERT INTO d17_model_holds VALUES(?,?,?,?)",
                    (identifier, f"user:{user}", tokens, cost),
                )
                await self.db.execute(
                    "DELETE FROM d13_model_meter WHERE day < ?", (discard_before,)
                )
            return True

    async def model_budget_totals(self, day: str) -> tuple[int, int, int]:
        rows = await self._rows(
            "SELECT requests,tokens,cost FROM model_daily WHERE day=? AND scope='global'", (day,)
        )
        return rows[0] if rows else (0, 0, 0)

    async def settle_model(
        self, day: str, user: str, token_delta: int, cost_delta: int, *, meter=None, overrun=False
    ) -> bool:
        async with self.transaction():
            if meter:
                cursor = await self.db.execute(
                    """UPDATE d13_model_meter SET input=?,output=?,estimated=?
                       WHERE id=? AND day=? AND estimated IS NULL""",
                    (*meter[1:4], meter[0], day),
                )
                if not cursor.rowcount:
                    return False
            await self.db.execute(
                "UPDATE model_daily SET tokens=max(0,tokens+?), cost=max(0,cost+?) "
                "WHERE day=? AND scope IN ('global',?)",
                (token_delta, cost_delta, day, f"user:{user}"),
            )
            if meter:
                (
                    identifier,
                    prompt,
                    completion,
                    estimated,
                    actual_model,
                    cached,
                    write,
                    reasoning,
                ) = meter
                await self.db.execute(
                    """UPDATE d17_model_attempts SET state=?,reason=NULL WHERE id=?""",
                    ("overrun" if overrun else "settled", identifier),
                )
                await self.db.execute(
                    "UPDATE d15_model_usage SET cached=?,cache_write=?,reasoning=? WHERE id=?",
                    (cached, write, reasoning, identifier),
                )
                if actual_model:
                    await self.db.execute(
                        "UPDATE d14_model_labels SET actual_model=? WHERE id=?",
                        (actual_model, identifier),
                    )
            return True

    async def model_attempt_state(self, identifier, previous, state, reason=None):
        return await self._write(
            "UPDATE d17_model_attempts SET state=?,reason=? WHERE id=? AND state=?",
            (state, reason, identifier, previous),
        )

    async def model_budget_frozen(self, day):
        return bool(
            await self._rows(
                "SELECT 1 FROM d17_model_attempts WHERE day=? AND state='overrun' LIMIT 1", (day,)
            )
        )

    async def release_model_hold(self, identifier):
        """Refund a reservation only if dispatch has not won the database CAS."""
        async with self.transaction():
            async with self.db.execute(
                """SELECT a.day,h.user_scope,h.tokens,h.cost FROM d17_model_attempts a
                   JOIN d17_model_holds h USING(id) WHERE a.id=? AND a.state='reserved'""",
                (identifier,),
            ) as cursor:
                hold = await cursor.fetchone()
            if not hold:
                return False
            day, user_scope, tokens, cost = hold
            await self.db.execute(
                "UPDATE d17_model_attempts SET state='released',reason='before_dispatch' WHERE id=?",
                (identifier,),
            )
            await self.db.execute(
                """UPDATE model_daily SET requests=max(0,requests-1),
                   tokens=max(0,tokens-?),cost=max(0,cost-?) WHERE day=? AND scope IN ('global',?)""",
                (tokens, cost, day, user_scope),
            )
            return True

    async def add_usage(self, user: str, model: str, prompt: int, output: int) -> None:
        await self._write(
            USAGE_UPDATE,
            (user, model, prompt, output),
        )

    async def add_agent_usage(
        self, user: str, revision: str, model: str, prompt: int, output: int
    ) -> None:
        async with self.transaction():
            if await self.check_generation(user, revision):
                await self.db.execute(USAGE_UPDATE, (user, model, prompt, output))

    async def usage(self, user: str | None) -> tuple[int, int, int]:
        sql = "SELECT coalesce(sum(requests),0), coalesce(sum(input),0), coalesce(sum(output),0)"
        if user is None:
            return (await self._rows(sql + " FROM usage"))[0]
        return (await self._rows(sql + " FROM usage WHERE user_id=?", (user,)))[0]
