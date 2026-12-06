"""Exercise the previous source tree against the upgraded authoritative database."""

import os
import subprocess
import sys
from pathlib import Path

from bigfatfish.daily_writing.storage import DailyStore
from bigfatfish.store import Store


async def test_actual_previous_program_upgrade_and_rollback(tmp_path, monkeypatch):
    import pytest

    previous = os.environ.get("BFF_PRE_DAILY_WRITING_SRC")
    if not previous:
        pytest.skip("set BFF_PRE_DAILY_WRITING_SRC to source before the additive migration")
    assert Path(previous, "bigfatfish", "store.py").is_file()
    path = tmp_path / "authoritative.db"
    env = dict(os.environ, PYTHONPATH=previous)
    code = """
import asyncio, sys
from bigfatfish.store import Store

async def main():
    async with Store.open(sys.argv[1]) as store:
        if sys.argv[2] == 'seed':
            await store.register('owner')
            await store.set_state('owner', 'allowed')
            await store.consent('owner')
            await store.record_chat('owner','default',1,'baseline question','baseline reply',('fixture',12,6))
            assert not await store._rows("SELECT * FROM sqlite_schema WHERE name='dw_config'")
        else:
            assert (await store.user('owner')) == ('allowed', True)
            assert (await store.history('owner', 1))[0][2] == 'baseline reply'
            assert await store._rows("SELECT body FROM dw_articles") == [('offline article',)]
            assert await store._rows("SELECT outcome FROM dw_parts") == [('accepted',)]
            assert await store._rows('PRAGMA integrity_check') == [('ok',)]
            await store.reset('owner', forget=True)
asyncio.run(main())
"""

    def old(stage):
        subprocess.run(
            [sys.executable, "-c", code, str(path), stage],
            cwd=tmp_path,
            env=env,
            check=True,
            capture_output=True,
            text=True,
        )

    old("seed")
    async with Store.open(path) as store:
        assert await store._rows("PRAGMA user_version") == [(11,)]
        assert len(list(tmp_path.glob("backups/pre-daily-writing-*.sqlite3"))) == 1
        assert await DailyStore(store).config()
        async with store.transaction():
            await store.db.execute(
                """INSERT INTO dw_subscriptions(scope,channel,account,peer,persona,endpoint,
                   profile_key,since,revision,timezone,model_since)
                   VALUES ('owner','qq','123','456','shen_jianwei','kimi','example',1,'r','UTC',1)"""
            )
            await store.db.execute(
                """INSERT INTO dw_jobs(id,scope,day,zone,start,end,generation,consent,version,
                   status,created,updated) VALUES ('job','owner','2026-12-05','UTC',1,2,'','r',11,'delivered',3,3)"""
            )
            await store.db.execute(
                """INSERT INTO dw_articles VALUES ('job','title','genre','mixed','offline article',9876543210)"""
            )
            await store.db.execute(
                """INSERT INTO dw_parts(id,article,position,body,hash,outcome,changed)
                   VALUES ('part','job',0,'offline article','hash','accepted',3)"""
            )
        assert not await store._rows("PRAGMA foreign_key_check")
    old("rollback")
    async with Store.open(path) as store:
        assert await store._rows("PRAGMA integrity_check") == [("ok",)]
        for table in ("dw_subscriptions", "dw_jobs", "dw_articles", "dw_parts"):
            assert not await store._rows(f"SELECT 1 FROM {table}")
