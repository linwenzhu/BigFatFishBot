from pathlib import Path

from test_bot import Harness

from bigfatfish.quality import analyze, export
from bigfatfish.store import Store


async def test_quality_is_separate_opt_in_with_feedback_and_withdrawal(tmp_path):
    path = tmp_path / "isolated.sqlite3"
    async with Store.open(path) as db:
        app = Harness(db)
        a = await app.approve_and_consent("alpha")
        await app.approve_and_consent("beta")
        await app.send("alpha", "未授权原文")
        assert await db._rows("SELECT count(*) FROM quality_turns") == [(0,)]
        await app.send("alpha", "/quality consent")
        await app.send("alpha", "独立合成记录")
        assert "已记录" in await app.send("alpha", "/good")
        event = (await db._rows("SELECT event_id FROM quality_turns"))[0][0]
        assert "没有可评价" in await app.send("beta", f"/bad {event}")
        await db.reset(a)
        assert await db._rows("SELECT count(*) FROM turns WHERE user_id=?", (a,)) == [(0,)]
        assert await db._rows("SELECT question FROM quality_turns") == [("独立合成记录",)]
        target = tmp_path / "exports" / "case.json"
        export(path, a, target)
        analyze(target, Path(target.parent / "analysis.json"))
        assert (target.stat().st_mode & 0o777) == 0o600
        await app.send("alpha", "/quality withdraw")
        assert await db._rows("SELECT count(*) FROM quality_turns") == [(0,)]
        assert await db._rows("SELECT count(*) FROM quality_feedback") == [(0,)]
