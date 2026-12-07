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


async def test_w4_upgrades_w3_and_allows_safe_disabled_downgrade(tmp_path):
    import pytest

    previous = os.environ.get("BFF_W3_SRC")
    if not previous:
        pytest.skip("set BFF_W3_SRC to the exact W3 source directory")
    path = tmp_path / "w4-state.sqlite3"
    env = dict(os.environ, PYTHONPATH=previous)
    old_code = """
import asyncio, sys
from bigfatfish.store import Store
from bigfatfish.daily_writing.settings import DailySettings
from bigfatfish.daily_writing.storage import DailyStore
async def main():
    async with Store.open(sys.argv[1]) as store:
        if sys.argv[2] == 'seed':
            await store.register('synthetic')
            await store.set_state('synthetic', 'allowed')
            await store.consent('synthetic')
            await store.record_chat('synthetic','default',1,'before','offline',('fixture',12,6))
            await DailyStore(store).configure(0, DailySettings())
        else:
            assert not (await DailyStore(store).config())[1].enabled
            assert await store._rows('SELECT body FROM dw_articles') == [('candidate preview',)]
            assert await store._rows('SELECT outcome FROM dw_parts') == [('accepted',)]
            assert (await store.history('synthetic',1))[0][2] == 'offline'
            await store.reset('synthetic', forget=True)
asyncio.run(main())
"""

    def old(stage):
        subprocess.run(
            [sys.executable, "-c", old_code, str(path), stage],
            cwd=tmp_path,
            env=env,
            check=True,
            capture_output=True,
        )

    old("seed")
    async with Store.open(path) as store:
        count = await store._rows("SELECT model_policy FROM dw_subscriptions")
        assert count == []
        async with store.transaction():
            db = store.db
            await db.execute(
                """INSERT INTO dw_subscriptions(scope,channel,account,peer,persona,endpoint,profile_key,
                   since,revision,timezone,model_since,model_policy,auto_due)
                   VALUES ('synthetic','qq','1','2','shen_jianwei','fixture','fixture',1,'r','UTC',1,4,10)"""
            )
            await db.execute(
                """INSERT INTO dw_jobs(id,scope,day,zone,start,end,generation,consent,version,status,
                   created,updated,trigger,intent) VALUES ('job','synthetic','2026-12-05','UTC',1,2,'','r',11,
                   'delivered',3,3,'manual','manual')"""
            )
            await db.execute(
                "INSERT INTO dw_articles VALUES ('job','title','genre','mixed','candidate preview',9876543210)"
            )
            await db.execute(
                """INSERT INTO dw_parts(id,article,position,body,hash,outcome,changed)
                   VALUES ('part','job',0,'candidate preview','hash','accepted',3)"""
            )
            await db.execute(
                """INSERT INTO dw_usage(attempt,day,scope_key,reserved,currency,system_reserved)
                   VALUES('test-attempt','2026-12-05','digest',10,'CNY',2)"""
            )
            # Downgrade: switch to a configuration that the strict W3 reader can consume.
            # New execution grants and original receipt records stay in their own columns.
            await db.execute(
                """UPDATE dw_subscriptions SET model_since=NULL,delivery=0,auto_due=NULL,manual_since=NULL,
                   review_since=NULL,revision=lower(hex(randomblob(16)))"""
            )
        assert not await store._rows("PRAGMA foreign_key_check")
    old("rollback")
    async with Store.open(path) as store:
        assert await store._rows("PRAGMA integrity_check") == [("ok",)]
        assert not await store._rows("SELECT * FROM dw_articles")
        assert await store._rows("SELECT currency,system_reserved FROM dw_usage") == [("CNY", 2)]


async def test_d17_preserves_w4_articles_receipts_and_attempts_on_disabled_downgrade(tmp_path):
    import pytest

    previous = os.environ.get("BFF_D17_BASELINE_SRC")
    if not previous:
        pytest.skip("set BFF_D17_BASELINE_SRC to the D17 integration baseline")
    path = tmp_path / "d17.sqlite3"
    code = """
import asyncio, sys
from bigfatfish.store import Store
from bigfatfish.daily_writing.storage import DailyStore

async def main():
    async with Store.open(sys.argv[1]) as store:
        if sys.argv[2] == 'seed':
            await store.register('fixture')
            await store.set_state('fixture', 'allowed')
            await store.consent('fixture')
            async with store.transaction():
                await store.db.execute(
                    "INSERT INTO dw_subscriptions(scope,channel,account,peer,persona,endpoint,profile_key,since,revision,timezone) "
                    "VALUES ('fixture','qq','bot','peer','shen_jianwei','fixture','fixture',1,'fixture','UTC')"
                )
                await store.db.execute(
                    "INSERT INTO dw_jobs(id,scope,day,zone,start,end,generation,consent,version,status,created,updated) "
                    "VALUES ('old','fixture','2026-12-06','UTC',1,2,'','fixture',13,'delivered',3,3)"
                )
                await store.db.execute(
                    "INSERT INTO dw_articles VALUES ('old','title','fiction','mixed','old article',9876543210)"
                )
                await store.db.execute(
                    "INSERT INTO dw_parts(id,article,position,body,hash,outcome,changed) "
                    "VALUES ('part','old',0,'old article','fixture','accepted',3)"
                )
        else:
            assert not (await DailyStore(store).config())[1].enabled
            assert (await store.user('fixture')) == ('allowed', True)
            assert await store._rows("SELECT body FROM dw_articles") == [('old article',)]
            assert await store._rows("SELECT outcome FROM dw_parts") == [('accepted',)]
            assert await store._rows("SELECT state FROM d17_model_attempts") == [('unknown',)]
            assert await store._rows("PRAGMA integrity_check") == [('ok',)]
            assert not await store._rows("PRAGMA foreign_key_check")

asyncio.run(main())
"""

    def old(stage):
        subprocess.run(
            [sys.executable, "-c", code, str(path), stage],
            cwd=tmp_path,
            env={"PYTHONPATH": previous},
            check=True,
            capture_output=True,
            text=True,
        )

    old("seed")
    async with Store.open(path) as store:
        assert await store._rows("SELECT provider_fingerprint FROM dw_jobs") == [(None,)]
        async with store.transaction():
            await store.db.execute(
                "INSERT INTO d13_model_meter(id,persona,day,reserved) VALUES "
                "('pending','shen_jianwei','2026-12-07',100)"
            )
            await store.db.execute(
                "INSERT INTO d17_model_attempts VALUES "
                "('pending','2026-12-07','daily_writing','USD','unknown','request_outcome_unknown')"
            )
    old("inspect")
    async with Store.open(path) as store:
        assert await store._rows("SELECT state,reason FROM d17_model_attempts") == [
            ("unknown", "request_outcome_unknown")
        ]
        assert await store._rows("SELECT outcome FROM dw_parts") == [("accepted",)]
