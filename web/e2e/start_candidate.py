"""Start the real candidate API with disposable synthetic users."""

import asyncio
import os
import sys
from pathlib import Path
from shutil import copyfile
from tempfile import TemporaryDirectory

from bigfatfish.store import Store, fingerprint
from bigfatfish.unified.cli import state_directory


async def seed(db: Path):
    async with Store.open(db) as store:
        await store.register(fingerprint("ui-fixture", "qq", "friend-a")[:32])
        pilot = fingerprint("ui-fixture", "qq", "pilot")[:32]
        await store.register(pilot)
        await store.set_state(pilot, "allowed")
        await store.consent(pilot)
        await store.grant_persona(pilot, "ace_taffy", True)


with TemporaryDirectory(prefix="bff-admin-e2e-") as directory:
    root = state_directory(Path(directory) / "core", "core")
    asyncio.run(seed(root / "bot.sqlite3"))
    personas = root / "personas"
    personas.mkdir()
    copyfile(Path("../characters/taffy/ace_taffy.json"), personas / "ace_taffy.json")
    os.environ["PERSONA_DIR"] = str(personas)
    os.environ["SILLYTAVERN_URL"] = "http://127.0.0.1:19997"
    os.environ["BFF_V2_QQ_TOKEN"] = "q" * 48
    os.environ["BFF_V2_ADMIN_KEY"] = "bffPlaywrightSyntheticAdminCredential20261201"
    sys.argv = [
        "bigfatfish-v2",
        "core",
        "--data-dir",
        str(root),
        "--demo",
        "--port",
        "18734",
        "--admin-dist",
        str(Path("dist").resolve()),
    ]
    from bigfatfish.unified.cli import main

    main()
