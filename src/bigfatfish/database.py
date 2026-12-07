import asyncio
import time
from pathlib import Path

import aiosqlite

from .daily_writing.schema import DAILY_ADDITIONS, DAILY_SCHEMA
from .files import backup_database
from .unified.journal import SCHEMA as TASK_SCHEMA

SCHEMA_VERSION = 11
D14_SCHEMA = (
    """CREATE TABLE IF NOT EXISTS quality_capture (
        event_id TEXT PRIMARY KEY REFERENCES quality_turns(event_id) ON DELETE CASCADE,
        metadata TEXT NOT NULL, parts TEXT NOT NULL
    )""",
    """CREATE TABLE IF NOT EXISTS quality_review (
        event_id TEXT PRIMARY KEY REFERENCES quality_turns(event_id) ON DELETE CASCADE,
        status TEXT NOT NULL, labels TEXT NOT NULL, note TEXT NOT NULL, rewrite TEXT NOT NULL
    )""",
    """CREATE TABLE IF NOT EXISTS quality_candidate (
        id TEXT PRIMARY KEY, event_id TEXT NOT NULL REFERENCES quality_turns(event_id) ON DELETE CASCADE,
        version INTEGER NOT NULL, kind TEXT NOT NULL, guidance TEXT NOT NULL, created INTEGER NOT NULL
    )""",
    """CREATE TRIGGER IF NOT EXISTS quality_revoke_draft AFTER DELETE ON quality_permission BEGIN
        UPDATE task_commits SET proposal=json_remove(proposal,'$.quality_draft')
        WHERE proposal IS NOT NULL AND json_valid(proposal)
        AND task_id IN (SELECT id FROM inbound_tasks WHERE user_scope=OLD.user_id);
    END""",
)
PRAGMAS = (
    "PRAGMA busy_timeout = 5000",
    "PRAGMA journal_mode = WAL",
    "PRAGMA foreign_keys = ON",
    "PRAGMA secure_delete = ON",
)

MODEL_METER_SCHEMA = (
    """CREATE TABLE IF NOT EXISTS d13_model_meter (
           id TEXT PRIMARY KEY, persona TEXT NOT NULL, day TEXT NOT NULL, reserved INTEGER NOT NULL,
           input INTEGER, output INTEGER, estimated INTEGER
       )""",
    "CREATE INDEX IF NOT EXISTS d13_meter_day ON d13_model_meter(day)",
    """CREATE TABLE IF NOT EXISTS d14_model_labels (
           id TEXT PRIMARY KEY REFERENCES d13_model_meter(id) ON DELETE CASCADE,
           provider TEXT NOT NULL, model TEXT NOT NULL, actual_model TEXT, started INTEGER NOT NULL
       )""",
    """CREATE TABLE IF NOT EXISTS d15_model_usage (
           id TEXT PRIMARY KEY REFERENCES d14_model_labels(id) ON DELETE CASCADE,
           profile_id TEXT NOT NULL, cached INTEGER, cache_write INTEGER, reasoning INTEGER
       )""",
    "CREATE INDEX IF NOT EXISTS d15_meter_profile ON d15_model_usage(profile_id)",
    "CREATE INDEX IF NOT EXISTS d14_model_by_profile ON d14_model_labels(provider,model,started)",
    """CREATE TABLE IF NOT EXISTS d17_model_attempts (
        id TEXT PRIMARY KEY REFERENCES d13_model_meter(id) ON DELETE CASCADE,
        day TEXT NOT NULL, purpose TEXT NOT NULL, currency TEXT NOT NULL,
        state TEXT NOT NULL, reason TEXT
    )""",
    "CREATE INDEX IF NOT EXISTS d17_model_attempts_day ON d17_model_attempts(day,state)",
    """CREATE TABLE IF NOT EXISTS d17_model_holds (
        id TEXT PRIMARY KEY REFERENCES d17_model_attempts(id) ON DELETE CASCADE,
        user_scope TEXT NOT NULL, tokens INTEGER NOT NULL, cost INTEGER NOT NULL
    )""",
)

MODEL_CONSENT = """CREATE TABLE IF NOT EXISTS model_consent (
    user_id TEXT NOT NULL REFERENCES users(id) ON DELETE CASCADE,
    scope TEXT NOT NULL,
    PRIMARY KEY(user_id,scope)
)"""
REVOKE_MODEL_CONSENT = """CREATE TRIGGER IF NOT EXISTS revoke_model_consent
    AFTER UPDATE OF consent ON users WHEN NEW.consent=0 BEGIN
        DELETE FROM model_consent WHERE user_id=NEW.id;
    END"""

MEMORY_TABLE = """
CREATE TABLE IF NOT EXISTS memory (
    user_id TEXT NOT NULL REFERENCES users(id) ON DELETE CASCADE,
    persona_id TEXT NOT NULL DEFAULT 'default',
    persona_version INTEGER NOT NULL DEFAULT 1,
    summary TEXT NOT NULL,
    preferences TEXT NOT NULL,
    PRIMARY KEY (user_id, persona_id)
)
"""

BUDGET_TABLE = """
CREATE TABLE IF NOT EXISTS model_daily (
    day TEXT NOT NULL,
    scope TEXT NOT NULL,
    requests INTEGER NOT NULL,
    tokens INTEGER NOT NULL,
    cost INTEGER NOT NULL,
    PRIMARY KEY (day, scope)
)
"""

MEMORY_ITEMS_TABLE = """
CREATE TABLE IF NOT EXISTS memory_items (
    id INTEGER PRIMARY KEY AUTOINCREMENT,
    user_id TEXT NOT NULL REFERENCES users(id) ON DELETE CASCADE,
    persona_id TEXT NOT NULL,
    persona_version INTEGER NOT NULL,
    kind TEXT NOT NULL CHECK (kind IN ('fact','event','reflection','work','legacy')),
    content TEXT NOT NULL,
    fact_key TEXT NOT NULL DEFAULT '',
    digest TEXT NOT NULL,
    provenance TEXT NOT NULL,
    sources TEXT NOT NULL DEFAULT '[]',
    created INTEGER NOT NULL,
    expires INTEGER,
    pinned INTEGER NOT NULL DEFAULT 0 CHECK (pinned IN (0,1)),
    supersedes_id INTEGER,
    UNIQUE(user_id, persona_id, kind, digest)
)
"""

TURNS_TABLE = """CREATE TABLE IF NOT EXISTS turns (
    id INTEGER PRIMARY KEY AUTOINCREMENT,
    user_id TEXT NOT NULL REFERENCES users(id) ON DELETE CASCADE,
    persona_id TEXT NOT NULL DEFAULT 'default',
    persona_version INTEGER NOT NULL DEFAULT 1,
    question TEXT NOT NULL,
    answer TEXT NOT NULL,
    event_id TEXT NOT NULL UNIQUE REFERENCES conversation_events(id) ON DELETE CASCADE
)"""

SCHEMA = (
    """CREATE TABLE IF NOT EXISTS conversation_profiles (
        persona_id TEXT PRIMARY KEY, configuration TEXT NOT NULL, updated INTEGER NOT NULL
    )""",
    """CREATE TABLE IF NOT EXISTS conversation_pilots (
        persona_id TEXT NOT NULL, user_id TEXT NOT NULL REFERENCES users(id) ON DELETE CASCADE,
        PRIMARY KEY (persona_id,user_id)
    )""",
    """CREATE TABLE IF NOT EXISTS users (
        id TEXT PRIMARY KEY,
        state TEXT NOT NULL DEFAULT 'pending' CHECK (state IN ('pending','allowed','blocked')),
        consent INTEGER NOT NULL DEFAULT 0,
        notice INTEGER NOT NULL DEFAULT 0,
        created INTEGER NOT NULL
    )""",
    """CREATE TABLE IF NOT EXISTS seen (
        fingerprint TEXT PRIMARY KEY,
        expires INTEGER NOT NULL
    )""",
    "CREATE INDEX IF NOT EXISTS seen_expiry ON seen(expires)",
    """CREATE TABLE IF NOT EXISTS conversation_events (
        id TEXT PRIMARY KEY,
        user_id TEXT NOT NULL REFERENCES users(id) ON DELETE CASCADE,
        persona_id TEXT NOT NULL,
        persona_version INTEGER NOT NULL,
        created INTEGER NOT NULL,
        turn_id INTEGER UNIQUE,
        origin_hash TEXT NOT NULL DEFAULT ''
    )""",
    "CREATE INDEX IF NOT EXISTS event_scope ON conversation_events(user_id,persona_id)",
    TURNS_TABLE,
    "CREATE INDEX IF NOT EXISTS turn_user_persona ON turns(user_id, persona_id, id)",
    BUDGET_TABLE,
    MEMORY_TABLE,
    MEMORY_ITEMS_TABLE,
    "CREATE INDEX IF NOT EXISTS memory_scope ON memory_items(user_id,persona_id,pinned DESC,id DESC)",
    "CREATE INDEX IF NOT EXISTS memory_scope_all ON memory_items(user_id,persona_id,id)",
    "CREATE INDEX IF NOT EXISTS memory_expiry ON memory_items(expires) WHERE pinned=0 AND expires IS NOT NULL",
    "CREATE UNIQUE INDEX IF NOT EXISTS memory_fact_key ON memory_items(user_id,persona_id,fact_key) WHERE kind='fact' AND fact_key<>''",
    """CREATE TABLE IF NOT EXISTS memory_sources (
        memory_id INTEGER NOT NULL REFERENCES memory_items(id) ON DELETE CASCADE,
        event_id TEXT NOT NULL REFERENCES conversation_events(id) ON DELETE CASCADE,
        PRIMARY KEY(memory_id,event_id)
    ) WITHOUT ROWID""",
    "CREATE INDEX IF NOT EXISTS memory_sources_event ON memory_sources(event_id)",
    """CREATE TABLE IF NOT EXISTS turn_memory_inputs (
        event_id TEXT NOT NULL REFERENCES conversation_events(id) ON DELETE CASCADE,
        memory_id INTEGER NOT NULL REFERENCES memory_items(id) ON DELETE CASCADE,
        PRIMARY KEY(event_id,memory_id)
    ) WITHOUT ROWID""",
    "CREATE INDEX IF NOT EXISTS turn_memory_input_item ON turn_memory_inputs(memory_id)",
    """CREATE TABLE IF NOT EXISTS turn_history_inputs (
        event_id TEXT NOT NULL REFERENCES conversation_events(id) ON DELETE CASCADE,
        prior_id TEXT NOT NULL REFERENCES conversation_events(id) ON DELETE CASCADE,
        PRIMARY KEY(event_id,prior_id)
    ) WITHOUT ROWID""",
    "CREATE INDEX IF NOT EXISTS turn_history_prior ON turn_history_inputs(prior_id)",
    """CREATE TABLE IF NOT EXISTS data_generation (
        user_id TEXT PRIMARY KEY REFERENCES users(id) ON DELETE CASCADE,
        revision TEXT NOT NULL
    )""",
    """CREATE TABLE IF NOT EXISTS plot_evidence (
        user_id TEXT NOT NULL REFERENCES users(id) ON DELETE CASCADE,
        persona_id TEXT NOT NULL,
        clue_id TEXT NOT NULL,
        revision TEXT NOT NULL,
        created INTEGER NOT NULL,
        PRIMARY KEY(user_id,persona_id,clue_id)
    ) WITHOUT ROWID""",
    """CREATE TABLE IF NOT EXISTS plot_chat_evidence (
        event_id TEXT PRIMARY KEY REFERENCES conversation_events(id) ON DELETE CASCADE,
        clue_id TEXT NOT NULL,
        revision TEXT NOT NULL
    ) WITHOUT ROWID""",
    """CREATE TABLE IF NOT EXISTS archive_progress (
        event_id TEXT PRIMARY KEY REFERENCES conversation_events(id) ON DELETE CASCADE,
        user_offset INTEGER NOT NULL,
        character_offset INTEGER NOT NULL
    ) WITHOUT ROWID""",
    """CREATE TABLE IF NOT EXISTS plot_discoveries (
        user_id TEXT NOT NULL REFERENCES users(id) ON DELETE CASCADE,
        persona_id TEXT NOT NULL,
        secret_id TEXT NOT NULL,
        revision TEXT NOT NULL,
        PRIMARY KEY(user_id,persona_id,secret_id)
    ) WITHOUT ROWID""",
    """CREATE TABLE IF NOT EXISTS plot_beliefs (
        user_id TEXT NOT NULL REFERENCES users(id) ON DELETE CASCADE,
        persona_id TEXT NOT NULL,
        clue_id TEXT NOT NULL,
        revision TEXT NOT NULL,
        label TEXT NOT NULL,
        content TEXT NOT NULL,
        event_id TEXT NOT NULL REFERENCES conversation_events(id) ON DELETE CASCADE,
        PRIMARY KEY(user_id,persona_id,clue_id)
    ) WITHOUT ROWID""",
    """CREATE TABLE IF NOT EXISTS narrative_state (
        user_id TEXT NOT NULL REFERENCES users(id) ON DELETE CASCADE,
        persona_id TEXT NOT NULL,
        persona_version INTEGER NOT NULL,
        content TEXT NOT NULL,
        expires INTEGER NOT NULL,
        last_turn INTEGER NOT NULL,
        evidence_turn INTEGER,
        PRIMARY KEY (user_id,persona_id)
    )""",
    """CREATE TABLE IF NOT EXISTS archive_retry (
        user_id TEXT NOT NULL REFERENCES users(id) ON DELETE CASCADE,
        persona_id TEXT NOT NULL,
        last_turn INTEGER NOT NULL,
        failure_count INTEGER NOT NULL DEFAULT 1,
        PRIMARY KEY (user_id,persona_id)
    )""",
    """CREATE TABLE IF NOT EXISTS usage (
        user_id TEXT NOT NULL REFERENCES users(id) ON DELETE CASCADE,
        model TEXT NOT NULL,
        requests INTEGER NOT NULL,
        input INTEGER NOT NULL,
        output INTEGER NOT NULL,
        PRIMARY KEY (user_id, model)
    )""",
    """CREATE TABLE IF NOT EXISTS persona_selection (
        user_id TEXT PRIMARY KEY REFERENCES users(id) ON DELETE CASCADE,
        persona_id TEXT NOT NULL
    )""",
    """CREATE TABLE IF NOT EXISTS persona_availability (
        persona_id TEXT PRIMARY KEY,
        enabled INTEGER NOT NULL CHECK (enabled IN (0,1))
    )""",
    """CREATE TABLE IF NOT EXISTS persona_grants (
        user_id TEXT NOT NULL REFERENCES users(id) ON DELETE CASCADE,
        persona_id TEXT NOT NULL, PRIMARY KEY(user_id,persona_id)
    ) WITHOUT ROWID""",
    """CREATE TABLE IF NOT EXISTS director_state (
        user_id TEXT NOT NULL REFERENCES users(id) ON DELETE CASCADE,
        persona_id TEXT NOT NULL, category TEXT NOT NULL, slot TEXT NOT NULL,
        status TEXT NOT NULL, content TEXT NOT NULL, version INTEGER NOT NULL,
        updated INTEGER NOT NULL, expires INTEGER NOT NULL,
        PRIMARY KEY(user_id,persona_id,category,slot)
    ) WITHOUT ROWID""",
    """CREATE TABLE IF NOT EXISTS director_sources (
        user_id TEXT NOT NULL, persona_id TEXT NOT NULL, category TEXT NOT NULL, slot TEXT NOT NULL,
        event_id TEXT NOT NULL REFERENCES conversation_events(id) ON DELETE CASCADE,
        PRIMARY KEY(user_id,persona_id,category,slot,event_id),
        FOREIGN KEY(user_id,persona_id,category,slot) REFERENCES director_state ON DELETE CASCADE
    ) WITHOUT ROWID""",
    """CREATE TRIGGER IF NOT EXISTS director_source_removed BEFORE DELETE ON conversation_events
        BEGIN
            DELETE FROM director_state WHERE (user_id,persona_id,category,slot) IN (
                SELECT user_id,persona_id,category,slot FROM director_sources WHERE event_id=OLD.id
            );
        END""",
    """CREATE TABLE IF NOT EXISTS quality_permission (
        user_id TEXT PRIMARY KEY REFERENCES users(id) ON DELETE CASCADE,
        enabled_at INTEGER NOT NULL
    )""",
    """CREATE TABLE IF NOT EXISTS quality_turns (
        event_id TEXT PRIMARY KEY,
        user_id TEXT NOT NULL REFERENCES quality_permission(user_id) ON DELETE CASCADE,
        persona_id TEXT NOT NULL, persona_version INTEGER NOT NULL, config_revision TEXT NOT NULL,
        model TEXT NOT NULL, created INTEGER NOT NULL, question TEXT NOT NULL, reply TEXT NOT NULL
    )""",
    "CREATE INDEX IF NOT EXISTS quality_user_recent ON quality_turns(user_id,persona_id,created)",
    "CREATE INDEX IF NOT EXISTS quality_expiry ON quality_turns(created)",
    """CREATE TABLE IF NOT EXISTS quality_feedback (
        event_id TEXT NOT NULL REFERENCES quality_turns(event_id) ON DELETE CASCADE,
        kind TEXT NOT NULL CHECK(kind IN ('good','bad','feedback','rewrite')),
        created INTEGER NOT NULL, note TEXT NOT NULL,
        PRIMARY KEY(event_id,kind)
    )""",
    """CREATE TABLE IF NOT EXISTS persona_state (
        user_id TEXT NOT NULL REFERENCES users(id) ON DELETE CASCADE,
        persona_id TEXT NOT NULL,
        persona_version INTEGER NOT NULL,
        state_json TEXT NOT NULL,
        PRIMARY KEY (user_id, persona_id)
    )""",
    """CREATE TABLE IF NOT EXISTS tool_preferences (
        user_id TEXT PRIMARY KEY REFERENCES users(id) ON DELETE CASCADE,
        auto_web INTEGER NOT NULL CHECK(auto_web IN (0,1)), timezone TEXT NOT NULL
    )""",
    """CREATE TABLE IF NOT EXISTS tool_source_sets (
        event_id TEXT PRIMARY KEY REFERENCES conversation_events(id) ON DELETE CASCADE,
        source_json TEXT NOT NULL, expires INTEGER NOT NULL
    )""",
    "CREATE INDEX IF NOT EXISTS tool_source_expiry ON tool_source_sets(expires)",
    """CREATE TABLE IF NOT EXISTS tool_daily (
        day TEXT NOT NULL, scope TEXT NOT NULL, tool TEXT NOT NULL,
        calls INTEGER NOT NULL, failed INTEGER NOT NULL, elapsed_ms INTEGER NOT NULL,
        timeouts INTEGER NOT NULL, denied INTEGER NOT NULL, sources INTEGER NOT NULL,
        PRIMARY KEY(day,scope,tool)
    )""",
    """CREATE TABLE IF NOT EXISTS web_daily (
        day TEXT NOT NULL, scope TEXT NOT NULL, used INTEGER NOT NULL,
        PRIMARY KEY(day,scope)
    )""",
    """CREATE TABLE IF NOT EXISTS search_sessions (
        user_id TEXT NOT NULL REFERENCES users(id) ON DELETE CASCADE,
        persona_id TEXT NOT NULL, entity TEXT NOT NULL, query TEXT NOT NULL,
        sources TEXT NOT NULL, updated INTEGER NOT NULL, expires INTEGER NOT NULL,
        PRIMARY KEY(user_id,persona_id)
    )""",
    "CREATE INDEX IF NOT EXISTS search_session_expiry ON search_sessions(expires)",
    """CREATE TABLE IF NOT EXISTS network_daily (
        day TEXT NOT NULL, scope TEXT NOT NULL, provider TEXT NOT NULL, operation TEXT NOT NULL,
        attempts INTEGER NOT NULL, succeeded INTEGER NOT NULL, failed INTEGER NOT NULL,
        unknown INTEGER NOT NULL, cost INTEGER NOT NULL, elapsed_ms INTEGER NOT NULL,
        input_tokens INTEGER NOT NULL, output_tokens INTEGER NOT NULL,
        PRIMARY KEY(day,scope,provider,operation)
    )""",
    """CREATE TABLE IF NOT EXISTS tool_dialogue (
        event_id TEXT PRIMARY KEY REFERENCES conversation_events(id) ON DELETE CASCADE,
        question TEXT NOT NULL, answer TEXT NOT NULL, expires INTEGER NOT NULL,
        direct INTEGER NOT NULL CHECK(direct IN (0,1))
    )""",
    "CREATE INDEX IF NOT EXISTS tool_dialogue_expiry ON tool_dialogue(expires)",
)

UPGRADE = (
    "ALTER TABLE turns ADD COLUMN persona_id TEXT NOT NULL DEFAULT 'default'",
    "ALTER TABLE turns ADD COLUMN persona_version INTEGER NOT NULL DEFAULT 1",
    "DROP INDEX IF EXISTS turn_user",
    "ALTER TABLE memory RENAME TO memory_v0",
    MEMORY_TABLE,
    "INSERT INTO memory (user_id, summary, preferences) SELECT user_id, summary, preferences FROM memory_v0",
    "DROP TABLE memory_v0",
)


async def migrate(connection: aiosqlite.Connection, path: Path | str) -> None:
    for pragma in PRAGMAS:
        async with connection.execute(pragma):
            pass
    await connection.execute("BEGIN IMMEDIATE")
    try:
        async with connection.execute("PRAGMA user_version") as rows:
            result = await rows.fetchone()
        version = result[0]
        if version > SCHEMA_VERSION:
            raise ValueError("SQLite 数据库版本高于当前程序支持的版本")
        async with connection.execute(
            "SELECT 1 FROM sqlite_schema WHERE type='table' AND name='tool_dialogue'"
        ) as rows:
            needs_dialogue = not await rows.fetchone()
        if version < SCHEMA_VERSION or needs_dialogue:
            async with connection.execute(
                "SELECT name FROM sqlite_schema WHERE type='table' AND name NOT LIKE 'sqlite_%'"
            ) as rows:
                tables = {name for (name,) in await rows.fetchall()}
            if tables:
                if (
                    not {"users", "turns", "memory", "seen", "usage"} <= tables
                    or path == ":memory:"
                ):
                    raise ValueError("无法识别现有 SQLite 数据结构")
                source = Path(path)
                destination = source.parent / "backups" / f"pre-persona-{time.time_ns()}.sqlite3"
                # A separate reader copies the last committed state while this writer holds the lock.
                await asyncio.to_thread(backup_database, source, destination)
                if version == 0:
                    for statement in UPGRADE:
                        await connection.execute(statement)
            if "turns" in tables:
                async with connection.execute("PRAGMA table_info(turns)") as rows:
                    columns = {row[1] for row in await rows.fetchall()}
                old_turns = "event_id" not in columns
                if old_turns:
                    await connection.execute("DROP INDEX IF EXISTS turn_user_persona")
                    await connection.execute("ALTER TABLE turns RENAME TO turns_v3")
            else:
                old_turns = False
            for statement in (*SCHEMA, *TASK_SCHEMA):
                await connection.execute(statement)
            if "archive_retry" in tables:
                async with connection.execute("PRAGMA table_info(archive_retry)") as rows:
                    retry_columns = {row[1] for row in await rows.fetchall()}
                if "failure_count" not in retry_columns:
                    await connection.execute(
                        "ALTER TABLE archive_retry ADD COLUMN failure_count INTEGER NOT NULL DEFAULT 1"
                    )
            if old_turns:
                await connection.execute("ALTER TABLE turns_v3 ADD COLUMN event_id TEXT")
                await connection.execute("UPDATE turns_v3 SET event_id=lower(hex(randomblob(16)))")
                await connection.execute(
                    "INSERT INTO conversation_events SELECT event_id,user_id,persona_id,persona_version,0,id,'' FROM turns_v3"
                )
                await connection.execute(
                    "INSERT INTO turns SELECT id,user_id,persona_id,persona_version,question,answer,event_id "
                    "FROM turns_v3 ORDER BY id"
                )
                await connection.execute("DROP TABLE turns_v3")
            if version < 3:
                # Older summaries have no verifiable source turns.
                for field in ("summary", "preferences"):
                    await connection.execute(
                        f"""INSERT OR IGNORE INTO memory_items
                        (user_id,persona_id,persona_version,kind,content,digest,provenance,created)
                        SELECT user_id,persona_id,persona_version,'legacy',{field},?,
                               'legacy_summary',strftime('%s','now') FROM memory
                        WHERE trim({field})<>''""",
                        (f"legacy.{field}",),
                    )
            async with connection.execute("PRAGMA foreign_key_check") as rows:
                if await rows.fetchone():
                    raise ValueError("迁移后的数据库外键校验失败")
            await connection.execute(f"PRAGMA user_version = {SCHEMA_VERSION}")
        async with connection.execute(
            "SELECT 1 FROM sqlite_schema WHERE name='quality_capture'"
        ) as rows:
            needs_quality = not await rows.fetchone()
        if needs_quality:
            if version == SCHEMA_VERSION and not needs_dialogue and path != ":memory:":
                source = Path(path)
                destination = source.parent / "backups" / f"pre-quality-{time.time_ns()}.sqlite3"
                await asyncio.to_thread(backup_database, source, destination)
            for statement in D14_SCHEMA:
                await connection.execute(statement)
        for statement in MODEL_METER_SCHEMA:
            await connection.execute(statement)
        await connection.execute(MODEL_CONSENT)
        await connection.execute(REVOKE_MODEL_CONSENT)
        if version == SCHEMA_VERSION and not needs_dialogue and path != ":memory:":
            async with connection.execute(
                "SELECT 1 FROM sqlite_schema WHERE type='table' AND name='dw_config'"
            ) as rows:
                needs_daily = not await rows.fetchone()
            if needs_daily:
                source = Path(path)
                destination = (
                    source.parent / "backups" / f"pre-daily-writing-{time.time_ns()}.sqlite3"
                )
                await asyncio.to_thread(backup_database, source, destination)
        for statement in DAILY_SCHEMA:
            await connection.execute(statement)
        for table, additions in DAILY_ADDITIONS.items():
            async with connection.execute(f"PRAGMA table_info({table})") as rows:
                columns = {row[1] for row in await rows.fetchall()}
            for name, definition in additions.items():
                if name not in columns:
                    await connection.execute(f"ALTER TABLE {table} ADD COLUMN {name} {definition}")
        await connection.commit()
    except BaseException:
        await connection.rollback()
        raise
