import asyncio
import hashlib
import time
from contextlib import asynccontextmanager
from pathlib import Path

import aiosqlite

SCHEMA = """
PRAGMA journal_mode = WAL;
PRAGMA foreign_keys = ON;
PRAGMA busy_timeout = 5000;
PRAGMA secure_delete = ON;
CREATE TABLE IF NOT EXISTS users (
    id TEXT PRIMARY KEY,
    state TEXT NOT NULL DEFAULT 'pending' CHECK (state IN ('pending','allowed','blocked')),
    consent INTEGER NOT NULL DEFAULT 0,
    notice INTEGER NOT NULL DEFAULT 0,
    created INTEGER NOT NULL
);
CREATE TABLE IF NOT EXISTS persona_selection (
    user_id TEXT PRIMARY KEY REFERENCES users(id) ON DELETE CASCADE,
    persona_id TEXT NOT NULL
);
CREATE TABLE IF NOT EXISTS persona_availability (
    persona_id TEXT PRIMARY KEY,
    enabled INTEGER NOT NULL CHECK (enabled IN (0,1))
);
CREATE TABLE IF NOT EXISTS seen (
    fingerprint TEXT PRIMARY KEY,
    expires INTEGER NOT NULL
);
CREATE INDEX IF NOT EXISTS seen_expiry ON seen(expires);
CREATE TABLE IF NOT EXISTS turns (
    id INTEGER PRIMARY KEY,
    user_id TEXT NOT NULL REFERENCES users(id) ON DELETE CASCADE,
    question TEXT NOT NULL,
    answer TEXT NOT NULL
);
CREATE INDEX IF NOT EXISTS turn_user ON turns(user_id, id);
CREATE TABLE IF NOT EXISTS memory (
    user_id TEXT PRIMARY KEY REFERENCES users(id) ON DELETE CASCADE,
    summary TEXT NOT NULL,
    preferences TEXT NOT NULL
);
CREATE TABLE IF NOT EXISTS usage (
    user_id TEXT NOT NULL REFERENCES users(id) ON DELETE CASCADE,
    model TEXT NOT NULL,
    requests INTEGER NOT NULL,
    input INTEGER NOT NULL,
    output INTEGER NOT NULL,
    PRIMARY KEY (user_id, model)
);
"""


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
    async def open(cls, path: Path):
        async with aiosqlite.connect(path, isolation_level=None) as connection:
            await connection.executescript(SCHEMA)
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

    async def claim(self, keys: list[str]) -> list[bool]:
        now = int(time.time())
        claimed = []
        async with self.transaction():
            if now - self.last_pruned >= 3600:
                await self.db.execute("DELETE FROM seen WHERE expires <= ?", (now,))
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

    async def user(self, user: str) -> tuple[str, bool]:
        rows = await self._rows("SELECT state, consent FROM users WHERE id=?", (user,))
        return (rows[0][0], bool(rows[0][1])) if rows else ("pending", False)

    async def set_state(self, user: str, state: str) -> bool:
        return bool(await self._write("UPDATE users SET state=? WHERE id=?", (state, user)))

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
        return rows[0][0] if rows else "default"

    async def select_persona(self, user: str, persona_id: str) -> None:
        await self._write(
            "INSERT INTO persona_selection VALUES (?, ?) "
            "ON CONFLICT (user_id) DO UPDATE SET persona_id=excluded.persona_id",
            (user, persona_id),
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

    async def history(self, user: str, limit: int) -> list[tuple[int, str, str]]:
        rows = await self._rows(
            "SELECT id, question, answer FROM turns WHERE user_id=? ORDER BY id DESC LIMIT ?",
            (user, limit),
        )
        return rows[::-1]

    async def memory(self, user: str) -> tuple[str, str]:
        rows = await self._rows("SELECT summary, preferences FROM memory WHERE user_id=?", (user,))
        return rows[0] if rows else ("", "")

    async def save_turn(self, user: str, question: str, answer: str) -> None:
        async with self.transaction():
            await self.db.execute(
                "INSERT INTO turns (user_id, question, answer) VALUES (?, ?, ?)",
                (user, question, answer),
            )
            await self.db.execute(
                """DELETE FROM turns WHERE user_id=? AND id < (
                   SELECT id FROM turns WHERE user_id=? ORDER BY id DESC LIMIT 1 OFFSET 299)""",
                (user, user),
            )

    async def compress(self, user: str, last_id: int, summary: str, preferences: str) -> None:
        async with self.transaction():
            await self.db.execute(
                "INSERT OR REPLACE INTO memory VALUES (?, ?, ?)", (user, summary, preferences)
            )
            await self.db.execute("DELETE FROM turns WHERE user_id=? AND id<=?", (user, last_id))

    async def reset(self, user: str, *, forget: bool = False) -> None:
        async with self.transaction():
            await self.db.execute("DELETE FROM turns WHERE user_id=?", (user,))
            if forget:
                await self.db.execute("DELETE FROM persona_selection WHERE user_id=?", (user,))
                await self.db.execute("DELETE FROM memory WHERE user_id=?", (user,))
                await self.db.execute("DELETE FROM usage WHERE user_id=?", (user,))
                await self.db.execute("UPDATE users SET consent=0, notice=0 WHERE id=?", (user,))

    async def add_usage(self, user: str, model: str, prompt: int, output: int) -> None:
        await self._write(
            """INSERT INTO usage VALUES (?, ?, 1, ?, ?)
               ON CONFLICT(user_id, model) DO UPDATE SET requests=requests+1,
               input=input+excluded.input, output=output+excluded.output""",
            (user, model, prompt, output),
        )

    async def usage(self, user: str | None) -> tuple[int, int, int]:
        sql = "SELECT coalesce(sum(requests),0), coalesce(sum(input),0), coalesce(sum(output),0)"
        if user is None:
            return (await self._rows(sql + " FROM usage"))[0]
        return (await self._rows(sql + " FROM usage WHERE user_id=?", (user,)))[0]
