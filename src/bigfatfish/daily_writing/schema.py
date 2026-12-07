"""Additive V11 migration. Old applications can open the same databases."""

DAILY_TABLES = frozenset(
    {
        "dw_config",
        "dw_once",
        "dw_secret",
        "dw_coverage",
        "dw_subscriptions",
        "dw_gaps",
        "dw_captures",
        "dw_material",
        "dw_history",
        "dw_jobs",
        "dw_articles",
        "dw_parts",
        "dw_usage",
        "dw_provider_grants",
        "dw_processing_grants",
        "dw_literary_materials",
        "dw_literary_sources",
        "dw_stage_attempts",
    }
)

DAILY_SCHEMA = (
    """CREATE TABLE IF NOT EXISTS dw_secret(
       id INTEGER PRIMARY KEY CHECK(id=1), secret BLOB NOT NULL)""",
    """CREATE TABLE IF NOT EXISTS dw_once(
       opaque TEXT NOT NULL, day TEXT NOT NULL, start REAL NOT NULL, end REAL NOT NULL,
       expires REAL NOT NULL, PRIMARY KEY(opaque,day))""",
    """CREATE TABLE IF NOT EXISTS dw_coverage(
       scope TEXT NOT NULL REFERENCES dw_subscriptions(scope) ON DELETE CASCADE,
       consent TEXT NOT NULL, revision INTEGER NOT NULL, start REAL NOT NULL, end REAL,
       PRIMARY KEY(scope,start))""",
    """CREATE TABLE IF NOT EXISTS dw_config(
        id INTEGER PRIMARY KEY CHECK(id=1), revision INTEGER NOT NULL, value TEXT NOT NULL
    )""",
    """CREATE TABLE IF NOT EXISTS dw_subscriptions(
        scope TEXT PRIMARY KEY REFERENCES users(id) ON DELETE CASCADE,
        channel TEXT NOT NULL, account TEXT NOT NULL, peer TEXT NOT NULL,
        persona TEXT NOT NULL, endpoint TEXT NOT NULL, profile_key TEXT NOT NULL, since REAL NOT NULL,
        revision TEXT NOT NULL, delivery INTEGER NOT NULL DEFAULT 0,
        delivery_since REAL, model_since REAL, timezone TEXT NOT NULL,
        pending_timezone TEXT, timezone_after REAL
    )""",
    """CREATE TABLE IF NOT EXISTS dw_gaps(
        scope TEXT NOT NULL REFERENCES dw_subscriptions(scope) ON DELETE CASCADE,
        stamp REAL NOT NULL, expires REAL NOT NULL
    )""",
    """CREATE TABLE IF NOT EXISTS dw_provider_grants(
        scope TEXT NOT NULL REFERENCES dw_subscriptions(scope) ON DELETE CASCADE,
        profile TEXT NOT NULL, profile_key TEXT NOT NULL, consent TEXT NOT NULL,
        grant_id TEXT NOT NULL, granted REAL NOT NULL,
        PRIMARY KEY(scope,profile)
    )""",
    """CREATE TABLE IF NOT EXISTS dw_captures(
        anchor TEXT PRIMARY KEY, scope TEXT NOT NULL REFERENCES dw_subscriptions(scope) ON DELETE CASCADE,
        generation TEXT NOT NULL, consent TEXT NOT NULL, version INTEGER NOT NULL,
        expires REAL NOT NULL
    )""",
    """CREATE TABLE IF NOT EXISTS dw_material(
        source TEXT PRIMARY KEY, scope TEXT NOT NULL REFERENCES dw_subscriptions(scope) ON DELETE CASCADE,
        generation TEXT NOT NULL, consent TEXT NOT NULL, version INTEGER NOT NULL,
        stamp REAL NOT NULL, side TEXT NOT NULL, body TEXT NOT NULL, expires REAL NOT NULL,
        history INTEGER NOT NULL DEFAULT 0
    )""",
    """CREATE INDEX IF NOT EXISTS dw_material_window ON dw_material(scope,stamp,source)""",
    """CREATE TABLE IF NOT EXISTS dw_history(
        scope TEXT NOT NULL REFERENCES dw_subscriptions(scope) ON DELETE CASCADE,
        consent TEXT NOT NULL, generation TEXT NOT NULL, profile_key TEXT NOT NULL,
        start REAL NOT NULL, end REAL NOT NULL, created REAL NOT NULL,
        PRIMARY KEY(scope,start,end)
    )""",
    """CREATE TABLE IF NOT EXISTS dw_jobs(
        id TEXT PRIMARY KEY, scope TEXT NOT NULL REFERENCES dw_subscriptions(scope) ON DELETE CASCADE,
        day TEXT NOT NULL, zone TEXT NOT NULL, start REAL NOT NULL, end REAL NOT NULL,
        generation TEXT NOT NULL, consent TEXT NOT NULL, version INTEGER NOT NULL,
        status TEXT NOT NULL, reason TEXT, profile TEXT, prompt_hash TEXT, bundle_hash TEXT,
        message_count INTEGER NOT NULL DEFAULT 0, partial INTEGER NOT NULL DEFAULT 0,
        attempt TEXT, reserved INTEGER, actual INTEGER, input_tokens INTEGER, output_tokens INTEGER, actual_model TEXT,
        flags TEXT,
        created REAL NOT NULL, updated REAL NOT NULL, UNIQUE(scope,day)
    )""",
    """CREATE INDEX IF NOT EXISTS dw_jobs_state ON dw_jobs(status,scope)""",
    """CREATE TABLE IF NOT EXISTS dw_articles(
        id TEXT PRIMARY KEY REFERENCES dw_jobs(id) ON DELETE CASCADE, title TEXT NOT NULL,
        genre TEXT NOT NULL, fiction_mode TEXT NOT NULL, body TEXT NOT NULL, expires REAL NOT NULL
    )""",
    """CREATE TABLE IF NOT EXISTS dw_parts(
        id TEXT PRIMARY KEY, article TEXT NOT NULL REFERENCES dw_articles(id) ON DELETE CASCADE,
        position INTEGER NOT NULL, body TEXT NOT NULL, hash TEXT NOT NULL,
        outcome TEXT NOT NULL DEFAULT 'ready', attempts INTEGER NOT NULL DEFAULT 0,
        lease TEXT, instance TEXT, changed REAL NOT NULL, retry_at REAL NOT NULL DEFAULT 0,
        UNIQUE(article,position)
    )""",
    """CREATE TABLE IF NOT EXISTS dw_usage(
        attempt TEXT PRIMARY KEY, day TEXT NOT NULL, scope_key TEXT NOT NULL,
        reserved INTEGER NOT NULL, actual INTEGER, blocked INTEGER NOT NULL DEFAULT 0
    )""",
    """CREATE INDEX IF NOT EXISTS dw_usage_day ON dw_usage(day,scope_key)""",
    """CREATE TABLE IF NOT EXISTS dw_processing_grants(
        scope TEXT NOT NULL REFERENCES dw_subscriptions(scope) ON DELETE CASCADE,
        purpose TEXT NOT NULL CHECK(purpose IN ('extract','memory','literary')),
        profile TEXT NOT NULL, profile_key TEXT NOT NULL, consent TEXT NOT NULL,
        grant_id TEXT NOT NULL, granted REAL NOT NULL,
        PRIMARY KEY(scope,purpose,profile)
    )""",
    """CREATE TABLE IF NOT EXISTS dw_literary_materials(
        cache_key TEXT PRIMARY KEY, scope TEXT NOT NULL REFERENCES dw_subscriptions(scope) ON DELETE CASCADE,
        generation TEXT NOT NULL, consent TEXT NOT NULL, day TEXT NOT NULL, zone TEXT NOT NULL,
        cutoff REAL NOT NULL, provider TEXT NOT NULL, grant_id TEXT NOT NULL, extractor_version TEXT NOT NULL,
        payload TEXT NOT NULL, created REAL NOT NULL, expires REAL NOT NULL, attempt TEXT NOT NULL,
        coverage INTEGER NOT NULL, channel TEXT NOT NULL, persona TEXT NOT NULL, persona_version INTEGER NOT NULL
    )""",
    "CREATE INDEX IF NOT EXISTS dw_literary_scope ON dw_literary_materials(scope,expires)",
    """CREATE TABLE IF NOT EXISTS dw_literary_sources(
        cache_key TEXT NOT NULL REFERENCES dw_literary_materials(cache_key) ON DELETE CASCADE,
        source TEXT NOT NULL REFERENCES dw_material(source) ON DELETE CASCADE,
        public_id TEXT NOT NULL, content_hash TEXT NOT NULL, PRIMARY KEY(cache_key,source)
    )""",
    "CREATE INDEX IF NOT EXISTS dw_literary_source ON dw_literary_sources(source)",
    *(
        f"""CREATE TRIGGER IF NOT EXISTS dw_literary_source_{action.lower()}
            BEFORE {action} ON dw_material BEGIN
              DELETE FROM dw_literary_materials WHERE cache_key IN
                (SELECT cache_key FROM dw_literary_sources WHERE source=OLD.source);
            END"""
        for action in ("UPDATE", "DELETE")
    ),
    *(
        f"""CREATE TRIGGER IF NOT EXISTS dw_literary_grant_{table}_{action.lower()}
            BEFORE {action} ON {table} BEGIN
              DELETE FROM dw_literary_materials WHERE scope=OLD.scope;
            END"""
        for table in ("dw_processing_grants", "dw_provider_grants")
        for action in ("UPDATE", "DELETE")
    ),
    """CREATE TABLE IF NOT EXISTS dw_stage_attempts(
        attempt TEXT PRIMARY KEY, job TEXT NOT NULL, channel TEXT NOT NULL, user_scope TEXT,
        day TEXT NOT NULL, purpose TEXT NOT NULL, stage TEXT NOT NULL,
        tokens INTEGER NOT NULL, system_reserved INTEGER NOT NULL, native_reserved INTEGER NOT NULL,
        native_actual INTEGER, system_actual INTEGER, model TEXT NOT NULL, profile_key TEXT NOT NULL,
        currency TEXT NOT NULL, fx INTEGER NOT NULL, reason TEXT, created REAL NOT NULL
    )""",
    "CREATE INDEX IF NOT EXISTS dw_stage_job ON dw_stage_attempts(job,purpose,stage)",
    """CREATE TRIGGER IF NOT EXISTS dw_stage_privacy AFTER DELETE ON dw_subscriptions
       BEGIN UPDATE dw_stage_attempts SET user_scope=NULL WHERE user_scope=OLD.scope; END""",
    """CREATE TRIGGER IF NOT EXISTS dw_privacy AFTER UPDATE OF consent,state ON users
    WHEN NEW.consent=0 OR NEW.state='blocked'
    BEGIN DELETE FROM dw_subscriptions WHERE scope=NEW.id; END""",
    """CREATE TRIGGER IF NOT EXISTS dw_role_revoke AFTER DELETE ON persona_grants
    BEGIN DELETE FROM dw_subscriptions WHERE scope=OLD.user_id AND persona=OLD.persona_id; END""",
    """CREATE TRIGGER IF NOT EXISTS dw_model_revoke AFTER DELETE ON model_consent
    BEGIN DELETE FROM dw_subscriptions WHERE scope=OLD.user_id AND endpoint=OLD.scope; END""",
    *(
        f"""CREATE TRIGGER IF NOT EXISTS dw_generation_{action.lower()} AFTER {action} ON data_generation
        BEGIN
          DELETE FROM dw_material WHERE scope=NEW.user_id AND generation<>NEW.revision;
          DELETE FROM dw_captures WHERE scope=NEW.user_id AND generation<>NEW.revision;
          DELETE FROM dw_parts WHERE article IN (SELECT id FROM dw_jobs
            WHERE scope=NEW.user_id AND generation<>NEW.revision);
          UPDATE dw_jobs SET status='cancelled',reason='generation_changed' WHERE scope=NEW.user_id
            AND generation<>NEW.revision AND status IN
              ('pending','generating','delivery_pending','delivering','partial');
        END"""
        for action in ("INSERT", "UPDATE")
    ),
)


# Allow an isolated database opened by an earlier W2/W3 implementation batch
# to advance using the same additive migration as the published baseline.
DAILY_ADDITIONS = {
    "dw_subscriptions": {
        "profile_key": "TEXT NOT NULL DEFAULT ''",
        "manual_since": "REAL",
        "review_since": "REAL",
        "auto_due": "REAL",
        "model_policy": "INTEGER NOT NULL DEFAULT 3",
        "retention_hours": "INTEGER NOT NULL DEFAULT 72",
        "article_days": "INTEGER NOT NULL DEFAULT 30",
        "extended_since": "REAL",
        "capture_paused": "INTEGER NOT NULL DEFAULT 0",
        "narration": "TEXT NOT NULL DEFAULT 'third' CHECK(narration IN ('third','first','second','free'))",
    },
    "dw_material": {"history": "INTEGER NOT NULL DEFAULT 0"},
    "dw_jobs": {
        "actual_model": "TEXT",
        "flags": "TEXT",
        "currency": "TEXT NOT NULL DEFAULT 'USD'",
        "trigger": "TEXT NOT NULL DEFAULT 'legacy'",
        "intent": "TEXT",
        "cutoff": "REAL",
        "snapshot": "TEXT",
        "delivery_until": "REAL",
        "article_created": "REAL",
        "config_revision": "INTEGER",
        "selected_profile": "TEXT",
        "selected_binding": "TEXT",
        "narration": "TEXT CHECK(narration IN ('third','first','second','free'))",
        "skill_version": "TEXT",
        "material_mode": "TEXT CHECK(material_mode IN ('chat','memory','literary'))",
        "extraction_profile": "TEXT",
    },
    "dw_parts": {"instance": "TEXT", "context_witness": "TEXT"},
    "dw_usage": {
        "blocked": "INTEGER NOT NULL DEFAULT 0",
        "currency": "TEXT NOT NULL DEFAULT 'USD'",
        "system_reserved": "INTEGER",
        "system_actual": "INTEGER",
        "fx_ppm": "INTEGER",
        "fx_basis": "TEXT",
        "fx_until": "REAL",
        "created": "REAL",
        "stage": "TEXT NOT NULL DEFAULT 'legacy'",
        "purpose": "TEXT",
    },
}
