"""Start the real candidate API with disposable synthetic users."""

import asyncio
import json
import os
import shutil
import sys
import time
from datetime import datetime
from pathlib import Path
from shutil import copyfile
from tempfile import TemporaryDirectory
from zoneinfo import ZoneInfo

from fastapi import Request
from fastapi.responses import JSONResponse

from bigfatfish.files import atomic_write
from bigfatfish.store import Store, fingerprint
from bigfatfish.unified.admin_auth import AdminCredentials, write_credentials
from bigfatfish.unified.cli import state_directory


async def seed(db: Path, channel: str):
    async with Store.open(db) as store:
        if channel == "ilink":
            await store.register(fingerprint("ui-fixture", channel, "friend-a")[:32])
            return
        pilot = (
            fingerprint(channel, "e2e-account", "e2e-sender")[:32]
            if channel == "qq"
            else fingerprint("ui-fixture", channel, "pilot")[:32]
        )
        await store.register(pilot)
        await store.set_state(pilot, "allowed")
        await store.consent(pilot)
        await store.grant_persona(pilot, "ace_taffy", True)
        now = int(time.time())
        await store._write("INSERT INTO quality_permission VALUES (?,?)", (pilot, now))
        await store.record_chat(
            pilot,
            "ace_taffy",
            1,
            "合成测试输入",
            "合成确认回复",
            ("fixture", 12, 6),
            quality=("合成测试输入", "合成确认回复", "synthetic-config"),
            quality_capture=(
                {
                    "generated_at": now,
                    "channel": "qq",
                    "engine": "legacy",
                    "actual_model": "fixture",
                    "reply_chars": 6,
                    "parts": 1,
                },
                [6],
            ),
        )


def install_pi_mode(app, control: Path) -> None:
    """Add a candidate-only switch for the deterministic Pi handshake test.

    The endpoint exists only in this Playwright entry point. It writes the
    fake-worker mode consumed by ``pi_worker_e2e.mjs``; no production module
    imports or exposes it.
    """

    @app.post("/__e2e__/pi-worker")
    async def pi_worker_mode(request: Request):
        try:
            payload = await request.json()
        except ValueError:
            payload = None
        mode = payload.get("mode") if isinstance(payload, dict) else None
        if mode not in {"ok", "fail"}:
            return JSONResponse({"detail": "mode must be ok or fail"}, status_code=422)
        control.parent.mkdir(parents=True, exist_ok=True)
        atomic_write(control, json.dumps({"mode": mode}))
        return {"mode": mode}


def install_daily_fixture(app, db_path):
    @app.post("/__e2e__/daily-writing")
    async def fixture():
        scope = fingerprint("qq", "e2e-account", "e2e-sender")[:32]
        day = datetime.now(ZoneInfo("Asia/Shanghai")).date().isoformat()
        now = int(time.time())
        async with Store.open(db_path) as store:
            await store.grant_persona(scope, "shen_jianwei", True)
            async with store.transaction():
                await store.db.execute(
                    """INSERT OR REPLACE INTO dw_subscriptions(scope,channel,account,peer,persona,endpoint,
                       profile_key,since,revision,timezone,model_since,model_policy,delivery,delivery_since,review_since)
                       VALUES (?,'qq','e2e-account','e2e-sender','shen_jianwei','synthetic','synthetic',?,
                       'synthetic','Asia/Shanghai',?,4,1,?,?)""",
                    (scope, now, now, now, now),
                )
                await store.db.execute(
                    """INSERT INTO dw_jobs(id,scope,day,zone,start,end,generation,consent,version,status,created,updated)
                       SELECT 'abcdef123456abcdef123456',?,?, 'Asia/Shanghai',?,?,coalesce(
                       (SELECT revision FROM data_generation WHERE user_id=?),''),'synthetic',1,'generated',?,?""",
                    (scope, day, now - 60, now + 60, scope, now, now),
                )
                await store.db.execute(
                    """INSERT INTO dw_articles VALUES ('abcdef123456abcdef123456','测试文集','随笔','fiction',?,?)""",
                    ("<img src=x onerror=alert(1)>", now + 3600),
                )
        return {"day": day}


with TemporaryDirectory(prefix="bff-admin-e2e-") as directory:
    root = state_directory(Path(directory) / "core", "core")
    wechat = state_directory(Path(directory) / "wechat", "core")
    asyncio.run(seed(root / "bot.sqlite3", "qq"))
    asyncio.run(seed(wechat / "bot.sqlite3", "ilink"))
    config = root / "dual.json"
    atomic_write(
        config,
        json.dumps(
            {
                "qq": str(root),
                "ilink": str(wechat),
                "limits": [20, 1000000, 100000],
                "release": "c2006a3",
            }
        ),
    )
    personas = root / "personas"
    personas.mkdir()
    copyfile(Path("../characters/taffy/ace_taffy.json"), personas / "ace_taffy.json")
    atomic_write(
        personas / "shen_jianwei.json",
        json.dumps(
            {"id": "shen_jianwei", "version": 1, "name": "合成角色 VERA", "visibility": "private"}
        ),
    )
    os.environ["PERSONA_DIR"] = str(personas)
    os.environ["SILLYTAVERN_URL"] = "http://127.0.0.1:19997"
    os.environ["BFF_V2_QQ_TOKEN"] = "q" * 48
    os.environ["BFF_V2_ILINK_TOKEN"] = "w" * 48
    os.environ["BFF_V2_ADMIN_KEY"] = "bffPlaywrightSyntheticAdminCredential20261201"
    write_credentials(
        root / "admin-auth.json",
        AdminCredentials.create("uiadmin", "PlaywrightAdminPassword2026"),
    )
    # Candidate-only Pi wiring: use the real pinned worker by default, with a
    # deterministic failing handshake for the preserve-config test. Production
    # settings are untouched; this env exists only inside the Playwright server.
    repo = Path(__file__).resolve().parents[2]
    worker = Path(__file__).with_name("pi_worker_e2e.mjs").resolve()
    real_worker = repo / "runtimes/pi/src/main.ts"
    pi_dependency = repo / "runtimes/pi/node_modules/@earendil-works/pi-agent-core/package.json"
    control = Path(__file__).resolve().parent.parent / "test-results/pi-worker-control.json"
    control.parent.mkdir(parents=True, exist_ok=True)
    atomic_write(control, '{"mode":"ok"}')
    node = shutil.which("node")
    pi_usable = bool(
        node and worker.is_file() and real_worker.is_file() and pi_dependency.is_file()
    )
    os.environ["PI_RUNTIME_ENABLED"] = "true" if pi_usable else "false"
    os.environ["AGENT_RUNTIME"] = "legacy"
    os.environ["PI_MAX_CONCURRENT_RUNS"] = "2"
    if pi_usable:
        os.environ["PI_WORKER_COMMAND"] = str(node)
        os.environ["PI_WORKER_SCRIPT"] = str(worker)
    port = os.environ.get("BFF_E2E_PORT", "18734")
    sys.argv = [
        "bigfatfish-v2",
        "core",
        "--dual-config",
        str(config),
        "--demo",
        "--port",
        port,
        "--admin-dist",
        str(Path("dist").resolve()),
    ]
    import bigfatfish.unified.cli as cli

    original_create_app = cli.create_app

    def create_app_with_pi_mode(*args, **kwargs):
        app = original_create_app(*args, **kwargs)
        install_pi_mode(app, control)
        install_daily_fixture(app, root / "bot.sqlite3")
        return app

    cli.create_app = create_app_with_pi_mode
    cli.main()
