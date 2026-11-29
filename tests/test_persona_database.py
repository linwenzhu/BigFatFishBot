import sqlite3
import stat
from contextlib import closing

import pytest

from bigfatfish import database
from bigfatfish.store import Store

LEGACY = """
CREATE TABLE users(id TEXT PRIMARY KEY, state TEXT, consent INTEGER, notice INTEGER, created INTEGER);
CREATE TABLE seen(fingerprint TEXT PRIMARY KEY, expires INTEGER);
CREATE TABLE turns(id INTEGER PRIMARY KEY, user_id TEXT REFERENCES users(id), question TEXT, answer TEXT);
CREATE INDEX turn_user ON turns(user_id, id);
CREATE TABLE memory(user_id TEXT PRIMARY KEY REFERENCES users(id), summary TEXT, preferences TEXT);
CREATE TABLE usage(user_id TEXT, model TEXT, requests INTEGER, input INTEGER, output INTEGER,
    PRIMARY KEY(user_id,model));
INSERT INTO users VALUES ('a','allowed',1,1,10),('b','allowed',1,1,20);
INSERT INTO seen VALUES ('fixture-key',300);
INSERT INTO turns VALUES (4,'a','旧提问','旧回复'),(5,'b','另一个用户','旧内容');
INSERT INTO memory VALUES ('a','旧摘要','旧偏好');
INSERT INTO usage VALUES ('a','fixture',2,10,20);
"""


def legacy(path):
    with closing(sqlite3.connect(path)) as connection:
        connection.executescript(LEGACY)


async def test_legacy_migration_backup_and_scoped_deletion(tmp_path):
    path = tmp_path / "bot.sqlite3"
    legacy(path)
    async with Store.open(path) as store:
        assert await store.history("a", 10) == [(4, "旧提问", "旧回复")]
        assert await store.memory("a") == ("旧摘要", "旧偏好")
        assert await store.usage("a") == (2, 10, 20)
        assert await store.user("a") == ("allowed", True)
        await store.select_persona("a", "another")
        assert await store.record_chat(
            "a",
            "another",
            4,
            "新人格提问",
            "新人格回复",
            ("fixture", 1, 2),
            state_json='{"emotion":"test"}',
        )
        assert await store.persona_state("a", "another") == (4, '{"emotion":"test"}')
        assert await store.persona_state("b", "another") is None
        latest = await store.history("a", 1, persona_id="another")
        assert len(latest) == 1
        await store.compress("a", latest[0][0], "新摘要", "新偏好", persona_id="another")
        assert await store.memory("a", persona_id="another") == ("新摘要", "新偏好")
        assert len(await store.history("a", 10)) == 1
        await store.reset("a", persona_id="another")
        assert await store.memory("a", persona_id="another") == ("新摘要", "新偏好")
        assert len(await store.history("a", 10)) == 1
        await store.reset("a", forget=True)
        assert not await store.history("a", 10)
        assert await store.memory("a", persona_id="another") == ("", "")
        assert await store.memory("a") == ("", "")
        assert await store.persona_state("a", "another") is None
        assert await store.usage("a") == (0, 0, 0)
        assert await store.user("a") == ("allowed", False)
        assert await store.selected_persona("a") == "default"
        assert len(await store.history("b", 10)) == 1
    async with Store.open(path):
        pass
    (backup,) = (tmp_path / "backups").glob("pre-persona-*.sqlite3")
    assert stat.S_IMODE(backup.stat().st_mode) == 0o600
    with closing(sqlite3.connect(backup)) as restored:
        assert restored.execute("PRAGMA integrity_check").fetchone() == ("ok",)
        assert restored.execute("PRAGMA user_version").fetchone() == (0,)
        assert restored.execute("SELECT * FROM turns WHERE user_id='a'").fetchone() == (
            4,
            "a",
            "旧提问",
            "旧回复",
        )


async def test_failed_migration_rolls_back_and_keeps_backup(tmp_path, monkeypatch):
    path = tmp_path / "bot.sqlite3"
    legacy(path)
    monkeypatch.setattr(database, "UPGRADE", (*database.UPGRADE, "SELECT * FROM missing_table"))
    with pytest.raises(sqlite3.OperationalError):
        async with Store.open(path):
            pytest.fail("migration unexpectedly opened")
    with closing(sqlite3.connect(path)) as origin:
        assert origin.execute("PRAGMA user_version").fetchone() == (0,)
        assert origin.execute("SELECT * FROM memory").fetchone() == ("a", "旧摘要", "旧偏好")
        assert len(origin.execute("PRAGMA table_info(turns)").fetchall()) == 4
    assert len(list((tmp_path / "backups").glob("*.sqlite3"))) == 1
