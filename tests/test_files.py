import os
import sqlite3
import stat
from contextlib import closing

import pytest

from bigfatfish.cli import backup, instance_lock
from bigfatfish.files import atomic_write, private_dir, read_private
from bigfatfish.store import Store


async def test_backup_online_and_independent_recovery(tmp_path):
    source = tmp_path / "live.sqlite3"
    target = tmp_path / "backups" / "snapshot.sqlite3"
    async with Store.open(source) as live:
        await live.register("fake-bot-user")
        await live.save_turn("fake-bot-user", "sample question", "sample response")
        backup(source, target)
        await live.reset("fake-bot-user", forget=True)
        assert await live.history("fake-bot-user", 10) == []

    assert stat.S_IMODE(target.stat().st_mode) == 0o600
    with closing(sqlite3.connect(target)) as restored:
        assert restored.execute("PRAGMA integrity_check").fetchone() == ("ok",)
        assert restored.execute("SELECT question, answer FROM turns").fetchone() == (
            "sample question",
            "sample response",
        )
    with pytest.raises(ValueError):
        backup(source, target)


def test_atomic_credentials_and_symlinks(tmp_path):
    directory = private_dir(tmp_path / "state")
    secret = directory / "secret"
    atomic_write(secret, "mock-only")
    assert read_private(secret) == "mock-only"
    assert stat.S_IMODE(secret.stat().st_mode) == 0o600
    link = directory / "link"
    os.symlink(secret, link)
    with pytest.raises(OSError):
        read_private(link)
    secret.chmod(0o644)
    with pytest.raises(ValueError):
        read_private(secret)


def test_instance_lock_prevents_simultaneous_account_use(tmp_path):
    with instance_lock(tmp_path), pytest.raises(ValueError), instance_lock(tmp_path):
        pass
    with instance_lock(tmp_path):
        pass
