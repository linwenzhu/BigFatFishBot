"""Start the real candidate API with disposable synthetic users."""

import asyncio
import json
import os
import sys
import time
from pathlib import Path
from shutil import copyfile
from tempfile import TemporaryDirectory

from bigfatfish.files import atomic_write
from bigfatfish.store import Store, fingerprint
from bigfatfish.unified.admin_auth import AdminCredentials, write_credentials
from bigfatfish.unified.cli import state_directory


async def seed(db: Path, channel: str):
    async with Store.open(db) as store:
        if channel == "ilink":
            await store.register(fingerprint("ui-fixture", channel, "friend-a")[:32])
            return
        pilot = fingerprint("ui-fixture", channel, "pilot")[:32]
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
    os.environ["PERSONA_DIR"] = str(personas)
    os.environ["SILLYTAVERN_URL"] = "http://127.0.0.1:19997"
    os.environ["BFF_V2_QQ_TOKEN"] = "q" * 48
    os.environ["BFF_V2_ILINK_TOKEN"] = "w" * 48
    os.environ["BFF_V2_ADMIN_KEY"] = "bffPlaywrightSyntheticAdminCredential20261201"
    write_credentials(
        root / "admin-auth.json",
        AdminCredentials.create("uiadmin", "PlaywrightAdminPassword2026"),
    )
    sys.argv = [
        "bigfatfish-v2",
        "core",
        "--dual-config",
        str(config),
        "--demo",
        "--port",
        "18734",
        "--admin-dist",
        str(Path("dist").resolve()),
    ]
    from bigfatfish.unified.cli import main

    main()
