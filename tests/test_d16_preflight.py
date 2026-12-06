import sqlite3
import sys

import pytest

from scripts.d16_deployment_preflight import backup_database, database_profile


def make_db(path, *, marker=True):
    connection = sqlite3.connect(path)
    connection.executescript(
        "CREATE TABLE users(id TEXT PRIMARY KEY);"
        "CREATE TABLE turns(id INTEGER PRIMARY KEY);"
        "CREATE TABLE inbound_tasks(id TEXT PRIMARY KEY);"
        "CREATE TABLE outbound_parts(id TEXT PRIMARY KEY);"
        "CREATE TABLE task_commits(task_id TEXT PRIMARY KEY);"
        "INSERT INTO users VALUES('u');"
        "INSERT INTO turns DEFAULT VALUES;"
        "PRAGMA user_version=11;"
    )
    connection.commit()
    connection.close()
    if marker:
        path.with_name(".bigfatfish-v2").write_text("core")


def test_database_profile_requires_regular_read_only_file(tmp_path):
    db = tmp_path / "bot.sqlite3"
    make_db(db)
    profile = database_profile(db)
    assert profile["schema"] == 11
    assert profile["integrity"] == "ok"
    assert profile["counts"]["users"] == 1
    missing = tmp_path / "missing.sqlite3"
    with pytest.raises(SystemExit):
        database_profile(missing)
    link = tmp_path / "link.sqlite3"
    link.symlink_to(db)
    with pytest.raises(SystemExit):
        database_profile(link)


def test_backup_uses_sqlite_api_and_verifies_counts(tmp_path):
    source = tmp_path / "source.sqlite3"
    make_db(source)
    target = tmp_path / "backups" / "source.sqlite3"
    profile = backup_database(source, target)
    assert target.is_file()
    assert target.stat().st_mode & 0o777 == 0o600
    assert profile["counts"] == database_profile(source)["counts"]
    with pytest.raises(SystemExit):
        backup_database(source, target)


def test_frozen_candidate_contains_no_acceptance_scripts():
    from pathlib import Path

    app = Path(sys.argv[0]).resolve().parents[1]
    if not (app / "ARTIFACT.json").is_file():
        pytest.skip("not running against a frozen candidate")
    assert not list((app / "scripts").glob("d16_*.py"))
