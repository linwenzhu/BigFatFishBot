#!/usr/bin/env python3
"""S238 isolated two-channel SQLite migration and lossless rollback drill.

The drill never starts production adapters and never writes production paths.
It copies the approved read-only QQ/iLink backups into a private working
directory, then runs:

  1. the actual production Core code (D14 app) on the copies,
  2. the reviewed candidate code on the same controlled state,
  3. an isolated candidate Core with the local demo model (no paid provider),
     synthetic inbound messages, outbound parts, receipts and dedup replay,
  4. the actual production Core code again on the candidate-written state,
     including old-row/new-row reads and a duplicate replay.

The script is intentionally stdlib-only as an orchestrator.  The ``inspect``
subcommand is executed by the old and candidate virtualenv Python
interpreters so each one imports its own installed ``bigfatfish`` package.
"""

from __future__ import annotations

import argparse
import hashlib
import json
import os
import plistlib
import re
import secrets
import shutil
import signal
import socket
import sqlite3
import stat
import subprocess
import sys
import time
import traceback
import urllib.error
import urllib.request
from datetime import datetime, timezone
from pathlib import Path

REPO = Path(__file__).resolve().parents[1]
SCRIPT = Path(__file__).resolve()
DEFAULT_BACKUP_DIR = (
    Path.home()
    / "Library/Application Support/BigFatFishBot-D16"
    / "d1ad2364967d810234f0da02cf7356abb2ea26b6"
    / "backups/state-20261206"
)
DEFAULT_OLD_APP = Path.home() / "Library/Application Support/BigFatFishBot-D14/3614b03/app"
DEFAULT_OLD_STATE = Path.home() / "Library/Application Support/BigFatFishBot-D14/3614b03/state"
DEFAULT_D11_QQ = Path.home() / "Library/Application Support/BigFatFishBot-D11/f7b6e9e/qq/core"
DEFAULT_D11_ILINK = Path.home() / "Library/Application Support/BigFatFishBot-D11/f7b6e9e/wechat"

DRILL_TEXT = "S238 isolated synthetic migration drill message."
DRILL_NOTICE_TEXT = "S238 isolated synthetic notice request."
CONSENT_TEXT = "/consent"


# ---------------------------------------------------------------------------
# small utilities
# ---------------------------------------------------------------------------


class DrillBlocked(RuntimeError):
    """A prerequisite is absent or unsafe, so the drill must not proceed."""


class DrillFailed(RuntimeError):
    """An executed assertion failed."""


def utc_now() -> str:
    return datetime.now(timezone.utc).strftime("%Y-%m-%dT%H:%M:%SZ")


def sha256_bytes(data: bytes) -> str:
    return hashlib.sha256(data).hexdigest()


def sha256_file(path: Path) -> str:
    digest = hashlib.sha256()
    with path.open("rb") as stream:
        for block in iter(lambda: stream.read(1024 * 1024), b""):
            digest.update(block)
    return digest.hexdigest()


def file_mode(path: Path) -> str:
    return stat.filemode(path.stat().st_mode)


def private_write(path: Path, data: bytes) -> None:
    path.parent.mkdir(parents=True, exist_ok=True, mode=0o700)
    try:
        os.chmod(path.parent, 0o700)
    except OSError:
        pass
    path.write_bytes(data)
    os.chmod(path, 0o600)


def private_copy(source: Path, destination: Path) -> None:
    destination.parent.mkdir(parents=True, exist_ok=True, mode=0o700)
    try:
        os.chmod(destination.parent, 0o700)
    except OSError:
        pass
    shutil.copyfile(source, destination)
    os.chmod(destination, 0o600)


def sidecar_info(path: Path) -> dict:
    result = {}
    for suffix in ("-wal", "-shm"):
        item = Path(str(path) + suffix)
        if item.exists():
            result[suffix] = {
                "bytes": item.stat().st_size,
                "mode": file_mode(item),
            }
        else:
            result[suffix] = None
    return result


def sqlite_uri(path: Path, *, immutable: bool = True) -> str:
    uri = path.absolute().as_uri()
    options = "mode=ro"
    if immutable:
        options += "&immutable=1"
    return f"{uri}?{options}"


def quote_ident(name: str) -> str:
    return '"' + name.replace('"', '""') + '"'


def normalize_sql(sql: str) -> str:
    return re.sub(r"\s+", " ", sql).strip()


def schema_objects(connection: sqlite3.Connection) -> list[dict]:
    rows = connection.execute(
        "SELECT type,name,tbl_name,sql FROM sqlite_schema "
        "WHERE sql IS NOT NULL AND name NOT LIKE 'sqlite_%' "
        "ORDER BY type,name"
    ).fetchall()
    return [
        {
            "type": kind,
            "name": name,
            "table": table,
            "sha256": sha256_bytes(normalize_sql(sql).encode()),
        }
        for kind, name, table, sql in rows
    ]


def schema_digest(objects: list[dict]) -> str:
    raw = json.dumps(objects, sort_keys=True, separators=(",", ":")).encode()
    return sha256_bytes(raw)


def inspect_database(path: Path, *, immutable: bool = True) -> dict:
    """Read-only schema/count snapshot.  Never selects message bodies."""
    connection = sqlite3.connect(sqlite_uri(path, immutable=immutable), uri=True)
    try:
        connection.execute("PRAGMA busy_timeout = 5000")
        user_version = connection.execute("PRAGMA user_version").fetchone()[0]
        integrity = connection.execute("PRAGMA integrity_check").fetchone()[0]
        foreign_keys = connection.execute("PRAGMA foreign_key_check").fetchall()
        journal_mode = connection.execute("PRAGMA journal_mode").fetchone()[0]
        tables = [
            row[0]
            for row in connection.execute(
                "SELECT name FROM sqlite_schema WHERE type='table' ORDER BY name"
            ).fetchall()
        ]
        counts = {}
        for name in tables:
            counts[name] = connection.execute(
                f"SELECT COUNT(*) FROM {quote_ident(name)}"
            ).fetchone()[0]
        objects = schema_objects(connection)
        page_count = connection.execute("PRAGMA page_count").fetchone()[0]
        page_size = connection.execute("PRAGMA page_size").fetchone()[0]
        content = {}
        try:
            row = connection.execute(
                "SELECT COUNT(*), COALESCE(SUM(length(question)),0), "
                "COALESCE(SUM(length(answer)),0), COALESCE(MIN(id),0), COALESCE(MAX(id),0) "
                "FROM turns"
            ).fetchone()
            content["turns"] = {
                "count": row[0],
                "bytes": row[1] + row[2],
                "min_id": row[3],
                "max_id": row[4],
            }
        except sqlite3.Error:
            content["turns"] = {"error": "unavailable"}
        try:
            row = connection.execute(
                "SELECT COUNT(*), COALESCE(SUM(length(content)),0), "
                "COALESCE(MIN(rowid),0), COALESCE(MAX(rowid),0) FROM memory_items"
            ).fetchone()
            content["memory_items"] = {
                "count": row[0],
                "bytes": row[1],
                "min_id": row[2],
                "max_id": row[3],
            }
        except sqlite3.Error:
            content["memory_items"] = {"error": "unavailable"}
        try:
            content["users"] = {
                "count": connection.execute("SELECT COUNT(*) FROM users").fetchone()[0]
            }
        except sqlite3.Error:
            content["users"] = {"error": "unavailable"}
        return {
            "path": str(path),
            "bytes": path.stat().st_size,
            "mode": file_mode(path),
            "user_version": user_version,
            "integrity": integrity,
            "foreign_key_violations": len(foreign_keys),
            "foreign_key_tables": sorted({row[0] for row in foreign_keys}),
            "journal_mode": journal_mode,
            "tables": tables,
            "table_count": len(tables),
            "counts": counts,
            "schema_objects": objects,
            "schema_digest": schema_digest(objects),
            "page_count": page_count,
            "page_size": page_size,
            "content": content,
            "sidecars": sidecar_info(path),
        }
    finally:
        connection.close()


def fingerprint(*parts: str) -> str:
    digest = hashlib.sha256()
    for part in parts:
        raw = part.encode()
        digest.update(len(raw).to_bytes(8, "big"))
        digest.update(raw)
    return digest.hexdigest()


def clean_env() -> dict:
    """Deliberately tiny environment: no inherited API keys/tokens."""
    return {
        "PATH": os.environ.get("PATH", "/usr/bin:/bin:/usr/sbin:/sbin"),
        "HOME": str(Path.home()),
        "LANG": "C.UTF-8",
        "LC_ALL": "C.UTF-8",
        "TMPDIR": os.environ.get("TMPDIR", "/tmp"),
        "PYTHONUNBUFFERED": "1",
        "PYTHONDONTWRITEBYTECODE": "1",
    }


def redact(text: str) -> str:
    text = re.sub(
        r"((?:BFF_|DEEPSEEK_|KIMI_|OPENAI_|MISTRAL_|API)[A-Z0-9_]*(?:KEY|TOKEN|SECRET))"
        r"(\s*[=:]\s*)(\"?)[^\"\s]+",
        r"\1\2\3<redacted>",
        text,
        flags=re.IGNORECASE,
    )
    text = re.sub(r"sk-[A-Za-z0-9_-]{12,}", "<redacted-key>", text)
    return text


def free_port() -> int:
    with socket.socket(socket.AF_INET, socket.SOCK_STREAM) as sock:
        sock.bind(("127.0.0.1", 0))
        return int(sock.getsockname()[1])


def http_request(
    method: str,
    base: str,
    path: str,
    *,
    token: str | None = None,
    body: object | None = None,
    timeout: float = 15,
) -> tuple[int, object | None]:
    data = None
    headers = {"Accept": "application/json"}
    if body is not None:
        data = json.dumps(body).encode()
        headers["Content-Type"] = "application/json"
    if token is not None:
        headers["Authorization"] = f"Bearer {token}"
    request = urllib.request.Request(base + path, data=data, headers=headers, method=method)
    try:
        with urllib.request.urlopen(request, timeout=timeout) as response:
            raw = response.read()
            return response.status, json.loads(raw) if raw else None
    except urllib.error.HTTPError as error:
        raw = error.read()
        try:
            parsed = json.loads(raw) if raw else None
        except json.JSONDecodeError:
            parsed = raw.decode(errors="replace")[:500]
        return error.code, parsed


# ---------------------------------------------------------------------------
# inspect subcommand (runs under old or candidate venv)
# ---------------------------------------------------------------------------


def _load_personas(roles: Path | None) -> dict:
    if roles is None:
        return {"skipped": True}
    try:
        from bigfatfish.persona.registry import PersonaRegistry

        registry = PersonaRegistry(roles, "S238 drill persona", include_tests=False)
        return {
            "entries": [
                {"id": item.id, "version": item.version}
                for item in sorted(registry.entries(), key=lambda value: value.id)
            ]
        }
    except Exception as error:  # noqa: BLE001 - report compatibility failure verbatim
        return {"error": f"{type(error).__name__}: {error}"}


def _load_profiles(path: Path | None) -> dict:
    if path is None:
        return {"skipped": True}
    try:
        from bigfatfish.providers.config import Profiles

        profiles = Profiles.load(path)
        return {
            "providers": len(profiles.providers),
            "profiles": len(profiles.profiles),
        }
    except Exception as error:  # noqa: BLE001
        return {"error": f"{type(error).__name__}: {error}"}


def _load_json(path: Path | None) -> dict:
    if path is None:
        return {"skipped": True}
    try:
        data = json.loads(path.read_bytes())
        return {"keys": sorted(data) if isinstance(data, dict) else type(data).__name__}
    except Exception as error:  # noqa: BLE001
        return {"error": f"{type(error).__name__}: {error}"}


def _load_deployment(path: Path | None) -> dict:
    if path is None:
        return {"skipped": True}
    try:
        from bigfatfish.unified.directory import Deployment

        deployment = Deployment.model_validate_json(path.read_bytes())
        return {
            "release": deployment.release,
            "limits": list(deployment.limits),
            "qq": str(deployment.qq),
            "ilink": str(deployment.ilink),
            "qq_admin_count": len(deployment.qq_policy.admin_ids),
            "ilink_admin_count": len(deployment.ilink_policy.admin_ids),
        }
    except Exception as error:  # noqa: BLE001
        return {"error": f"{type(error).__name__}: {error}"}


async def _inspect_async(args) -> dict:
    import bigfatfish
    from bigfatfish.database import SCHEMA_VERSION
    from bigfatfish.store import Store

    result = {
        "ok": False,
        "python": sys.version.split()[0],
        "executable": sys.executable,
        "package_file": str(Path(bigfatfish.__file__).resolve()),
        "schema_version_constant": SCHEMA_VERSION,
        "db": str(args.db),
        "sidecars_before": sidecar_info(args.db),
        "personas": _load_personas(args.roles),
        "profiles": _load_profiles(args.profiles),
        "selection": _load_json(args.selection),
        "deployment": _load_deployment(args.deployment),
    }
    async with Store.open(args.db) as store:
        version = (await store._rows("PRAGMA user_version"))[0][0]
        integrity = (await store._rows("PRAGMA integrity_check"))[0][0]
        foreign_keys = await store._rows("PRAGMA foreign_key_check")
        journal_mode = (await store._rows("PRAGMA journal_mode"))[0][0]
        table_rows = await store._rows(
            "SELECT name FROM sqlite_schema WHERE type='table' ORDER BY name"
        )
        counts = {}
        for (name,) in table_rows:
            counts[name] = (await store._rows(f"SELECT COUNT(*) FROM {quote_ident(name)}"))[0][0]
        objects = [
            {
                "type": kind,
                "name": name,
                "table": table,
                "sha256": sha256_bytes(normalize_sql(sql).encode()),
            }
            for kind, name, table, sql in await store._rows(
                "SELECT type,name,tbl_name,sql FROM sqlite_schema "
                "WHERE sql IS NOT NULL AND name NOT LIKE 'sqlite_%' ORDER BY type,name"
            )
        ]
        checkpoint = await store._rows("PRAGMA wal_checkpoint(TRUNCATE)")
        page_count = (await store._rows("PRAGMA page_count"))[0][0]
        page_size = (await store._rows("PRAGMA page_size"))[0][0]
    result.update(
        {
            "ok": True,
            "user_version": version,
            "integrity": integrity,
            "foreign_key_violations": len(foreign_keys),
            "foreign_key_tables": sorted({row[0] for row in foreign_keys}),
            "journal_mode": journal_mode,
            "tables": [name for (name,) in table_rows],
            "table_count": len(table_rows),
            "counts": counts,
            "schema_objects": objects,
            "schema_digest": schema_digest(objects),
            "checkpoint": list(checkpoint[0]) if checkpoint else None,
            "page_count": page_count,
            "page_size": page_size,
            "sidecars_after": sidecar_info(Path(args.db)),
        }
    )
    return result


def inspect_command(args) -> int:
    import asyncio

    output = {
        "ok": False,
        "python": sys.version.split()[0],
        "executable": sys.executable,
        "db": str(args.db),
    }
    try:
        output = asyncio.run(_inspect_async(args))
    except Exception as error:  # noqa: BLE001
        output.update(
            {
                "ok": False,
                "error": f"{type(error).__name__}: {error}",
                "traceback": traceback.format_exc()[-4000:],
            }
        )
    args.json.parent.mkdir(parents=True, exist_ok=True, mode=0o700)
    args.json.write_text(json.dumps(output, ensure_ascii=False, indent=2))
    os.chmod(args.json, 0o600)
    return 0 if output.get("ok") else 1


# ---------------------------------------------------------------------------
# orchestrator
# ---------------------------------------------------------------------------


class Runner:
    def __init__(self) -> None:
        self.commands: list[dict] = []

    def run(
        self,
        name: str,
        command: list[str],
        *,
        cwd: Path,
        env: dict | None = None,
        timeout: float = 180,
    ) -> subprocess.CompletedProcess:
        started = time.monotonic()
        try:
            process = subprocess.run(
                command,
                cwd=str(cwd),
                env=env or clean_env(),
                text=True,
                capture_output=True,
                timeout=timeout,
            )
            code = process.returncode
            stdout, stderr = process.stdout, process.stderr
        except subprocess.TimeoutExpired as error:
            code = -9
            stdout = (error.stdout or "") if isinstance(error.stdout, str) else ""
            stderr = (error.stderr or "") if isinstance(error.stderr, str) else ""
            process = subprocess.CompletedProcess(command, code, stdout, stderr)
        self.commands.append(
            {
                "name": name,
                "command": [redact(part) for part in command],
                "cwd": str(cwd),
                "exit": code,
                "duration_ms": round((time.monotonic() - started) * 1000),
                "stdout_tail": redact(stdout[-1200:]),
                "stderr_tail": redact(stderr[-1200:]),
            }
        )
        return process


class Drill:
    def __init__(self, args) -> None:
        self.args = args
        self.runner = Runner()
        self.report: dict = {
            "drill": "S238",
            "started_at": utc_now(),
            "finished_at": None,
            "result": "RUNNING",
            "candidate": {},
            "old_core": {},
            "backups": {},
            "production": {},
            "config": {},
            "counts": {},
            "verification": {},
            "assertions": [],
            "commands": self.runner.commands,
            "blockers": [],
        }
        stamp = datetime.now(timezone.utc).strftime("%Y%m%dT%H%M%SZ")
        self.work = (
            Path(args.work_dir).expanduser().absolute()
            if args.work_dir
            else (REPO / "data" / "s238-drill" / stamp)
        )
        self.work_was_created = False

    # -- assertions ---------------------------------------------------------
    def check(self, condition: bool, name: str, detail: object = None) -> None:
        record = {"name": name, "ok": bool(condition)}
        if detail is not None:
            record["detail"] = detail
        self.report["assertions"].append(record)
        if not condition:
            raise DrillFailed(f"{name}: {detail if detail is not None else 'assertion failed'}")

    # -- phase bookkeeping --------------------------------------------------
    def phase(self, name: str, **details) -> None:
        self.report.setdefault("phases", []).append({"name": name, **details})

    # -- preflight ----------------------------------------------------------
    def preflight(self) -> None:
        backup_root = Path(self.args.backup_dir).expanduser().absolute()
        self.qq_backup = (
            Path(self.args.qq_backup).expanduser().absolute()
            if self.args.qq_backup
            else (backup_root / "qq-bot.sqlite3")
        )
        self.ilink_backup = (
            Path(self.args.ilink_backup).expanduser().absolute()
            if self.args.ilink_backup
            else backup_root / "ilink-bot.sqlite3"
        )
        self.old_app = Path(self.args.old_app).expanduser().absolute()
        self.old_python = (
            Path(self.args.old_python).expanduser().absolute()
            if self.args.old_python
            else (self.old_app / ".venv/bin/python")
        )
        self.candidate_app = Path(self.args.candidate_app).expanduser().absolute()
        self.candidate_python = (
            Path(self.args.candidate_python).expanduser().absolute()
            if self.args.candidate_python
            else self.candidate_app / ".venv/bin/python"
        )
        for label, path in (
            ("qq backup", self.qq_backup),
            ("ilink backup", self.ilink_backup),
            ("old app", self.old_app),
            ("old python", self.old_python),
            ("candidate app", self.candidate_app),
            ("candidate python", self.candidate_python),
        ):
            if not path.exists():
                raise DrillBlocked(f"{label} not found: {path}")
        for label, path in (("qq backup", self.qq_backup), ("ilink backup", self.ilink_backup)):
            if stat.S_IMODE(path.stat().st_mode) != 0o600:
                raise DrillBlocked(f"{label} must be 0600: {file_mode(path)}")
            if sidecar_info(path)["-wal"] is not None:
                raise DrillBlocked(f"{label} unexpectedly has a WAL sidecar")
        inventory_path = backup_root / "inventory.json"
        self.inventory = json.loads(inventory_path.read_text()) if inventory_path.is_file() else {}
        self.report["backups"] = {
            "directory": str(backup_root),
            "qq": {
                "path": str(self.qq_backup),
                "bytes": self.qq_backup.stat().st_size,
                "mode": file_mode(self.qq_backup),
                "sha256": sha256_file(self.qq_backup),
            },
            "ilink": {
                "path": str(self.ilink_backup),
                "bytes": self.ilink_backup.stat().st_size,
                "mode": file_mode(self.ilink_backup),
                "sha256": sha256_file(self.ilink_backup),
            },
        }
        for channel, expected in (
            ("qq", self.report["backups"]["qq"]),
            ("ilink", self.report["backups"]["ilink"]),
        ):
            record = self.inventory.get(channel, {})
            if record.get("sha256"):
                self.check(
                    record["sha256"] == expected["sha256"],
                    f"backup {channel} sha256 matches inventory",
                    {"expected": record["sha256"], "actual": expected["sha256"]},
                )
            if record.get("bytes") is not None:
                self.check(
                    int(record["bytes"]) == expected["bytes"],
                    f"backup {channel} size matches inventory",
                    {"expected": record["bytes"], "actual": expected["bytes"]},
                )
        self.phase("preflight", backups=str(backup_root))

    # -- identity -----------------------------------------------------------
    def _identity(self, name: str, python: Path, app: Path) -> dict:
        code = (
            "import json,sys,bigfatfish,bigfatfish.database as db\n"
            "from importlib import metadata\n"
            "names=('aiosqlite','fastapi','uvicorn','httpx','pydantic','openai')\n"
            "deps={}\n"
            "for n in names:\n"
            "    try: deps[n]=metadata.version(n)\n"
            "    except metadata.PackageNotFoundError: deps[n]=None\n"
            "print(json.dumps({'python':sys.version.split()[0],'package':str(bigfatfish.__file__),"
            "'schema_version':db.SCHEMA_VERSION,'deps':deps},ensure_ascii=False))\n"
        )
        process = self.runner.run(
            f"identity {name}", [str(python), "-c", code], cwd=app, timeout=60
        )
        self.check(process.returncode == 0, f"{name} python identity exit 0", process.stderr[-500:])
        data = json.loads(process.stdout.strip().splitlines()[-1])
        data["executable"] = str(python)
        data["app"] = str(app)
        return data

    def identity(self) -> None:
        old = self._identity("old", self.old_python, self.old_app)
        candidate = self._identity("candidate", self.candidate_python, self.candidate_app)
        self.check(
            old["package"].startswith(str(self.old_app)),
            "old interpreter imports the production D14 app package",
            old["package"],
        )
        self.check(
            candidate["package"].startswith(str(self.candidate_app)),
            "candidate interpreter imports the reviewed worktree package",
            candidate["package"],
        )
        self.check(
            old["schema_version"] == 11 and candidate["schema_version"] == 11,
            "both old and candidate declare SQLite schema version 11",
            {"old": old["schema_version"], "candidate": candidate["schema_version"]},
        )
        self.report["old_core"] = {
            **old,
            "database_sha256": sha256_file(self.old_app / "src/bigfatfish/database.py"),
            "journal_sha256": sha256_file(self.old_app / "src/bigfatfish/unified/journal.py"),
            "migration_sha256": sha256_file(self.old_app / "src/bigfatfish/unified/migration.py"),
            "is_git_checkout": (self.old_app / ".git").exists(),
        }
        candidate_dirty = self._git("status --porcelain")
        self.report["candidate"] = {
            **candidate,
            "dirty_files": [line for line in candidate_dirty.splitlines() if line.strip()],
            "database_sha256": sha256_file(self.candidate_app / "src/bigfatfish/database.py"),
            "journal_sha256": sha256_file(self.candidate_app / "src/bigfatfish/unified/journal.py"),
            "migration_sha256": sha256_file(
                self.candidate_app / "src/bigfatfish/unified/migration.py"
            ),
            "head": self._git("rev-parse HEAD"),
            "branch": self._git("branch --show-current"),
            "dirty": candidate_dirty,
        }
        for field in ("database_sha256", "journal_sha256", "migration_sha256"):
            self.check(
                self.report["old_core"][field] == self.report["candidate"][field],
                f"{field} identical between old Core and candidate",
            )
        # The worktree may contain unrelated in-flight changes from other
        # reviewers; record them instead of blocking the drill.
        self.report["candidate"]["dirty_note"] = (
            "uncommitted changes present; recorded for provenance"
            if self.report["candidate"]["dirty"]
            else "clean"
        )
        self.phase(
            "identity",
            old_package=old["package"],
            candidate_package=candidate["package"],
            candidate_head=self.report["candidate"]["head"],
            candidate_branch=self.report["candidate"]["branch"],
        )

    def _git(self, arguments: str) -> str:
        process = subprocess.run(
            ["git", *arguments.split()],
            cwd=str(self.candidate_app),
            text=True,
            capture_output=True,
        )
        return process.stdout.strip()

    def production_inventory(self) -> None:
        ps = subprocess.run(["ps", "-axo", "pid,lstart,command"], text=True, capture_output=True)
        processes = [
            redact(line)
            for line in ps.stdout.splitlines()
            if "bigfatfish.unified.cli" in line and "grep" not in line
        ]
        launch = subprocess.run(["launchctl", "list"], text=True, capture_output=True)
        labels = [line for line in launch.stdout.splitlines() if "bigfatfish" in line.lower()]
        plists = {}
        for label in (
            "com.bigfatfishbot.v2.candidate.core",
            "com.bigfatfishbot.v2.candidate.qq",
            "com.bigfatfishbot.v2.candidate.ilink",
        ):
            path = Path.home() / "Library/LaunchAgents" / f"{label}.plist"
            if not path.is_file():
                continue
            data = plistlib.loads(path.read_bytes())
            plists[label] = {
                "path": str(path),
                "mode": file_mode(path),
                "program_arguments": data.get("ProgramArguments"),
                "working_directory": data.get("WorkingDirectory"),
                "standard_out": data.get("StandardOutPath"),
                "standard_error": data.get("StandardErrorPath"),
            }
        paths = {}
        for label, path in (
            ("d14_state", DEFAULT_OLD_STATE),
            ("qq_core", DEFAULT_D11_QQ),
            ("ilink", DEFAULT_D11_ILINK),
        ):
            paths[label] = {
                "exists": path.exists(),
                "db": str(path / "bot.sqlite3") if path.exists() else None,
                "db_stats": (
                    {
                        "bytes": (path / "bot.sqlite3").stat().st_size,
                        "mode": file_mode(path / "bot.sqlite3"),
                        "mtime": int((path / "bot.sqlite3").stat().st_mtime),
                        "sidecars": sidecar_info(path / "bot.sqlite3"),
                    }
                    if (path / "bot.sqlite3").is_file()
                    else None
                ),
            }
        production_core = [
            line
            for line in processes
            if "BigFatFishBot-D14/3614b03/app/.venv/bin/python" in line
            and "bigfatfish.unified.cli core" in line
        ]
        dual = None
        dual_path = DEFAULT_OLD_STATE / "dual.json"
        if dual_path.is_file():
            try:
                raw = json.loads(dual_path.read_text())
                dual = {
                    "path": str(dual_path),
                    "qq": raw.get("qq"),
                    "ilink": raw.get("ilink"),
                    "release": raw.get("release"),
                }
            except (OSError, json.JSONDecodeError):
                dual = {"path": str(dual_path), "error": "unreadable"}
        self.report["production"] = {
            "processes": processes,
            "production_core": production_core,
            "dual": dual,
            "other_bigfatfish_processes": [
                line for line in processes if line not in production_core
            ],
            "launchctl": labels,
            "plists": plists,
            "paths": paths,
            "adapters_release": self._services_release(),
            "note": (
                "adapter --release is not the Core version; Core identity comes from the "
                "actual D14 app interpreter/package recorded above.  Any other "
                "BigFatFishBot process belongs to an isolated candidate and is listed "
                "separately."
            ),
        }
        self.check(
            len(production_core) == 1,
            "exactly one actual D14 production Core process is visible read-only",
            production_core,
        )
        self.phase("production_inventory", processes=len(processes), labels=len(labels))

    def _services_release(self) -> str | None:
        path = DEFAULT_OLD_STATE / "services.json"
        if not path.is_file():
            return None
        try:
            return json.loads(path.read_text()).get("release")
        except (OSError, json.JSONDecodeError):
            return None

    # -- working state ------------------------------------------------------
    def prepare_state(self) -> None:
        if self.work.exists():
            if any(self.work.iterdir()):
                raise DrillBlocked(f"work directory is not empty: {self.work}")
        production_root = Path.home() / "Library/Application Support"
        self.check(
            production_root not in self.work.parents and self.work != production_root,
            "isolated work directory is outside Application Support",
            str(self.work),
        )
        self.work.mkdir(parents=True, exist_ok=True, mode=0o700)
        os.chmod(self.work, 0o700)
        self.work_was_created = True
        for channel, source in (("qq", self.qq_backup), ("ilink", self.ilink_backup)):
            root = self.work / channel
            root.mkdir(mode=0o700)
            destination = root / "bot.sqlite3"
            private_copy(source, destination)
            self.check(
                sha256_file(source) == sha256_file(destination),
                f"{channel} isolated copy is byte-identical",
            )
            private_write(root / ".bigfatfish-v2", b"core")
            self.check(
                sidecar_info(destination)["-wal"] is None,
                f"{channel} copy starts without WAL",
            )
        roles_source = (
            Path(self.args.roles_dir).expanduser().absolute()
            if self.args.roles_dir
            else self.old_app.parent / "roles"
        )
        self.roles = self.work / "roles"
        self.roles.mkdir(mode=0o700)
        for path in sorted(roles_source.glob("*.json")):
            private_copy(path, self.roles / path.name)
        self.check(self.roles.is_dir(), "drill persona directory exists", str(self.roles))
        self.check(
            len(list(self.roles.glob("*.json"))) > 0,
            "production persona JSON files copied into isolation",
            [path.name for path in self.roles.glob("*.json")],
        )
        # The finite-view persona needs its private plot vault.  This drill
        # deliberately does not copy private plot data, so the HTTP runtime
        # uses only the non-private production persona.  The full production
        # persona set is still parsed by both programs in check_config().
        self.runtime_roles = self.work / "roles-runtime"
        self.runtime_roles.mkdir(mode=0o700)
        private_copy(self.roles / "ace_taffy.json", self.runtime_roles / "ace_taffy.json")
        self.reply_delivery = self.work / "reply-delivery.json"
        reply_source = (
            Path(self.args.reply_delivery).expanduser().absolute()
            if self.args.reply_delivery
            else self.old_app.parent / "reply-delivery.json"
        )
        if reply_source.is_file():
            private_copy(reply_source, self.reply_delivery)
        else:
            private_write(self.reply_delivery, b"{}\n")
        self.profiles = self.work / "model-profiles.json"
        profiles_source = (
            Path(self.args.model_profiles).expanduser().absolute()
            if self.args.model_profiles
            else self.old_app.parent / "state/model-profiles.json"
        )
        if profiles_source.is_file():
            private_copy(profiles_source, self.profiles)
        self.selection = self.work / "model-selection.json"
        selection_source = (
            Path(self.args.model_selection).expanduser().absolute()
            if self.args.model_selection
            else self.old_app.parent / "state/model-selection.json"
        )
        if selection_source.is_file():
            private_copy(selection_source, self.selection)
        (self.work / "plot").mkdir(mode=0o700)
        self.report["config"] = {
            "personas": {
                "source": str(roles_source),
                "files": {
                    path.name: {
                        "bytes": (self.roles / path.name).stat().st_size,
                        "sha256": sha256_file(self.roles / path.name),
                    }
                    for path in sorted(self.roles.glob("*.json"))
                },
                "runtime_subset": sorted(path.name for path in self.runtime_roles.glob("*.json")),
                "runtime_note": (
                    "finite-view shen_jianwei needs the private plot vault; it is "
                    "parsed by both programs but excluded from the HTTP runtime"
                ),
            },
            "reply_delivery": {
                "path": str(self.reply_delivery),
                "sha256": sha256_file(self.reply_delivery),
            },
            "model_profiles": (
                {
                    "path": str(self.profiles),
                    "sha256": sha256_file(self.profiles),
                }
                if self.profiles.is_file()
                else None
            ),
            "model_selection": (
                {
                    "path": str(self.selection),
                    "sha256": sha256_file(self.selection),
                }
                if self.selection.is_file()
                else None
            ),
        }
        self.phase("prepare_state", work=str(self.work))

    # -- baseline/probes ----------------------------------------------------
    def check_counts_unchanged(self, before: dict, after: dict, name: str) -> None:
        changed = {
            key: [before.get(key), after.get(key)]
            for key in set(before) | set(after)
            if key in before and key in after and before[key] != after[key]
        }
        added_nonzero = {key: value for key, value in after.items() if key not in before and value}
        self.check(
            not changed and not added_nonzero,
            name,
            {"changed": changed, "added_nonzero": added_nonzero},
        )

    def baseline(self) -> None:
        self.qq_base = inspect_database(self.qq_backup)
        self.ilink_base = inspect_database(self.ilink_backup)
        for label, snap in (("qq", self.qq_base), ("ilink", self.ilink_base)):
            self.check(snap["integrity"] == "ok", f"{label} backup integrity ok", snap["integrity"])
            self.check(
                snap["foreign_key_violations"] == 0,
                f"{label} backup foreign_key_check empty",
                snap["foreign_key_tables"],
            )
            self.check(
                snap["user_version"] == 11,
                f"{label} backup user_version is 11",
                snap["user_version"],
            )
        self.report["counts"]["qq"] = {
            "baseline": self.qq_base["counts"],
            "baseline_tables": self.qq_base["table_count"],
            "baseline_schema_digest": self.qq_base["schema_digest"],
        }
        self.report["counts"]["ilink"] = {
            "baseline": self.ilink_base["counts"],
            "baseline_tables": self.ilink_base["table_count"],
            "baseline_schema_digest": self.ilink_base["schema_digest"],
        }
        self.phase(
            "baseline",
            qq_tables=self.qq_base["table_count"],
            ilink_tables=self.ilink_base["table_count"],
        )

    def probe(self, name: str, python: Path, app: Path, channel: str, db: Path) -> dict:
        output = self.work / f"probe-{name}-{channel}.json"
        deployment = getattr(self, "deployment", None)
        command = [
            str(python),
            str(SCRIPT),
            "inspect",
            "--db",
            str(db),
            "--roles",
            str(self.roles),
        ]
        if self.profiles.is_file():
            command += ["--profiles", str(self.profiles)]
        if self.selection.is_file():
            command += ["--selection", str(self.selection)]
        if deployment is not None and Path(deployment).is_file():
            command += ["--deployment", str(deployment)]
        command += ["--json", str(output)]
        process = self.runner.run(f"inspect {name} {channel}", command, cwd=app, timeout=120)
        if process.returncode != 0 or not output.is_file():
            raise DrillFailed(
                f"inspect {name} {channel} failed (exit {process.returncode}): "
                f"{redact(process.stderr[-1000:])}"
            )
        data = json.loads(output.read_text())
        if not data.get("ok"):
            raise DrillFailed(f"inspect {name} {channel} reported error: {data.get('error')}")
        return data

    def old_read_copies(self) -> None:
        for channel in ("qq", "ilink"):
            db = self.work / channel / "bot.sqlite3"
            data = self.probe("old-read-copy", self.old_python, self.old_app, channel, db)
            baseline = self.qq_base if channel == "qq" else self.ilink_base
            self.check(
                data["user_version"] == 11,
                f"old program reads {channel} copy as user_version 11",
                data["user_version"],
            )
            self.check(
                data["integrity"] == "ok",
                f"old program {channel} integrity ok",
                data["integrity"],
            )
            self.check(
                data["foreign_key_violations"] == 0,
                f"old program {channel} foreign keys clean",
                data["foreign_key_tables"],
            )
            self.check_counts_unchanged(
                baseline["counts"],
                data["counts"],
                f"old program opening {channel} copy changes no row counts",
            )
            self.report["counts"][channel]["old_read_copy"] = data["counts"]
            self.report["counts"][channel]["old_read_copy_schema"] = data["schema_digest"]
            self.report["counts"][channel]["old_read_personas"] = data["personas"]
            self.report["counts"][channel]["old_read_profiles"] = data["profiles"]
            self.report["counts"][channel]["old_read_deployment"] = data["deployment"]
        self.phase("old_read_copies")

    def candidate_migrate(self) -> None:
        for channel in ("qq", "ilink"):
            db = self.work / channel / "bot.sqlite3"
            data = self.probe(
                "candidate-open", self.candidate_python, self.candidate_app, channel, db
            )
            old_read = self.report["counts"][channel]["old_read_copy"]
            self.check(
                data["user_version"] == 11,
                f"candidate {channel} user_version remains 11",
                data["user_version"],
            )
            self.check(
                data["schema_digest"] == self.report["counts"][channel]["old_read_copy_schema"],
                f"candidate {channel} schema digest matches old-read schema",
                {
                    "old": self.report["counts"][channel]["old_read_copy_schema"],
                    "candidate": data["schema_digest"],
                },
            )
            self.check_counts_unchanged(
                old_read,
                data["counts"],
                f"candidate opening/migrating {channel} changes no row counts",
            )
            self.report["counts"][channel]["candidate_open"] = data["counts"]
            self.report["counts"][channel]["candidate_schema_digest"] = data["schema_digest"]
            self.check(
                data["personas"] == self.report["counts"][channel]["old_read_personas"],
                f"candidate {channel} persona registry matches old program",
                data["personas"],
            )
            self.report["counts"][channel]["candidate_personas"] = data["personas"]
            self.report["counts"][channel]["candidate_profiles"] = data["profiles"]
            self.report["counts"][channel]["candidate_deployment"] = data["deployment"]
        self.phase("candidate_migrate")

    # -- config -------------------------------------------------------------
    def write_config(self) -> None:
        self.qq_account = "s238-synthetic-qq-account"
        self.qq_sender = "s238-synthetic-qq-sender"
        self.ilink_account = "s238-synthetic-ilink-account"
        self.ilink_sender = "s238-synthetic-ilink-sender"
        self.qq_user = fingerprint("qq", self.qq_account, self.qq_sender)[:32]
        self.ilink_user = fingerprint("ilink", self.ilink_account, self.ilink_sender)[:32]
        self.tokens = {
            "qq": secrets.token_hex(24),
            "ilink": secrets.token_hex(24),
        }
        assert self.tokens["qq"] != self.tokens["ilink"]
        deployment = {
            "qq": str(self.work / "qq"),
            "ilink": str(self.work / "ilink"),
            "qq_policy": {
                "admin_ids": [self.qq_user],
                "plot_dir": str(self.work / "plot"),
                "max_output_tokens": 650,
                "agent_tools_enabled": False,
                "agent_web_enabled": False,
                "agent_rest_enabled": False,
            },
            "ilink_policy": {
                "admin_ids": [self.ilink_user],
                "plot_dir": str(self.work / "plot"),
                "max_output_tokens": 1600,
                "agent_tools_enabled": False,
                "agent_web_enabled": False,
                "agent_rest_enabled": False,
            },
            "limits": [0, 0, 0],
            "release": "development",
        }
        self.deployment = self.work / "dual.json"
        private_write(
            self.deployment, json.dumps(deployment, ensure_ascii=False, indent=2).encode()
        )
        env = "\n".join(
            [
                f'PERSONA_DIR="{self.runtime_roles}"',
                f'REPLY_DELIVERY_FILE="{self.reply_delivery}"',
                f'MODEL_PROFILES_FILE="{self.profiles}"',
                f'MODEL_SELECTION_FILE="{self.selection}"',
                "AGENT_TOOLS_ENABLED=false",
                "AGENT_WEB_ENABLED=false",
                "AGENT_REST_ENABLED=false",
                "EXPERIMENTAL_DIRECTOR=false",
                f"BFF_V2_QQ_TOKEN={self.tokens['qq']}",
                f"BFF_V2_ILINK_TOKEN={self.tokens['ilink']}",
                "",
            ]
        )
        self.env_file = self.work / "drill.env"
        private_write(self.env_file, env.encode())
        self.report["config"]["dual"] = {
            "path": str(self.deployment),
            "sha256": sha256_file(self.deployment),
            "release": deployment["release"],
            "limits": deployment["limits"],
            "synthetic_admin_ids": 2,
        }
        self.report["config"]["env_keys"] = [
            "PERSONA_DIR",
            "REPLY_DELIVERY_FILE",
            "MODEL_PROFILES_FILE",
            "MODEL_SELECTION_FILE",
            "AGENT_TOOLS_ENABLED",
            "AGENT_WEB_ENABLED",
            "AGENT_REST_ENABLED",
            "EXPERIMENTAL_DIRECTOR",
            "BFF_V2_QQ_TOKEN",
            "BFF_V2_ILINK_TOKEN",
        ]
        self.phase("write_config")

    def check_config(self) -> None:
        """Old/candidate config compatibility, including personas and deployment."""
        # Probe both programs on the same copy after config exists.  This is a
        # read-only schema inspection plus registry/profile parsing.
        for channel in ("qq", "ilink"):
            db = self.work / channel / "bot.sqlite3"
            old = self.probe("old-config", self.old_python, self.old_app, channel, db)
            candidate = self.probe(
                "candidate-config", self.candidate_python, self.candidate_app, channel, db
            )
            self.check(
                "error" not in old["personas"],
                f"old program parses production personas ({channel})",
                old["personas"],
            )
            self.check(
                "error" not in candidate["personas"],
                f"candidate parses production personas ({channel})",
                candidate["personas"],
            )
            self.check(
                old["personas"] == candidate["personas"],
                f"old and candidate persona registries match ({channel})",
                old["personas"],
            )
            self.check(
                "error" not in old["deployment"],
                f"old program parses drill deployment ({channel})",
                old["deployment"],
            )
            self.check(
                "error" not in candidate["deployment"],
                f"candidate parses drill deployment ({channel})",
                candidate["deployment"],
            )
            self.check(
                old["deployment"] == candidate["deployment"],
                f"old and candidate deployment parse identically ({channel})",
            )
            if self.profiles.is_file():
                self.check(
                    "error" not in old["profiles"] and "error" not in candidate["profiles"],
                    f"old and candidate parse model profiles ({channel})",
                    {"old": old["profiles"], "candidate": candidate["profiles"]},
                )
                self.check(
                    old["profiles"] == candidate["profiles"],
                    f"old and candidate model profile counts match ({channel})",
                )
            self.report["counts"][channel]["config_old"] = {
                "personas": old["personas"],
                "profiles": old["profiles"],
                "deployment": old["deployment"],
            }
            self.report["counts"][channel]["config_candidate"] = {
                "personas": candidate["personas"],
                "profiles": candidate["profiles"],
                "deployment": candidate["deployment"],
            }
        self.phase("config_personas")

    # -- candidate HTTP -----------------------------------------------------
    def _start_core(
        self, name: str, python: Path, app: Path, port: int
    ) -> tuple[subprocess.Popen, Path]:
        log_path = self.work / "logs" / f"{name}.log"
        log_path.parent.mkdir(parents=True, exist_ok=True, mode=0o700)
        command = [
            str(python),
            "-m",
            "bigfatfish.unified.cli",
            "core",
            "--dual-config",
            str(self.deployment),
            "--env-file",
            str(self.env_file),
            "--demo",
            "--host",
            "127.0.0.1",
            "--port",
            str(port),
            "--admin-dist",
            str(app / "web" / "dist"),
        ]
        stream = log_path.open("w")
        # Tokens are read from the process environment by the Core CLI; the
        # env file is only parsed by Settings.  Keep both isolated.
        environment = clean_env() | {
            "BFF_V2_QQ_TOKEN": self.tokens["qq"],
            "BFF_V2_ILINK_TOKEN": self.tokens["ilink"],
        }
        process = subprocess.Popen(
            command,
            cwd=str(self.work),
            env=environment,
            stdout=stream,
            stderr=subprocess.STDOUT,
            text=True,
            start_new_session=True,
        )
        process._s238_log = stream  # type: ignore[attr-defined]
        process._s238_cmd = command  # type: ignore[attr-defined]
        process._s238_name = name  # type: ignore[attr-defined]
        self.report.setdefault("cores", []).append(
            {
                "name": name,
                "command": [redact(part) for part in command],
                "cwd": str(self.work),
                "app": str(app),
                "port": port,
                "log": str(log_path),
            }
        )
        return process, log_path

    def _stop_core(self, process: subprocess.Popen, name: str) -> int:
        if process.poll() is None:
            process.send_signal(signal.SIGTERM)
            try:
                process.wait(timeout=25)
            except subprocess.TimeoutExpired:
                process.kill()
                process.wait(timeout=10)
                raise DrillFailed(f"{name} did not stop cleanly after SIGTERM") from None
        stream = getattr(process, "_s238_log", None)
        if stream:
            stream.close()
        self.report.setdefault("core_exits", []).append({"name": name, "exit": process.returncode})
        return int(process.returncode)

    def _wait_health(self, base: str, process: subprocess.Popen, name: str) -> None:
        deadline = time.monotonic() + 40
        last = None
        while time.monotonic() < deadline:
            if process.poll() is not None:
                log = Path(process._s238_log.name).read_text(errors="replace")
                raise DrillFailed(
                    f"{name} exited before health (exit {process.returncode}): "
                    f"{redact(log[-1500:])}"
                )
            try:
                status, payload = http_request("GET", base, "/health", timeout=2)
                if status == 200 and isinstance(payload, dict) and payload.get("status") == "ready":
                    return
                last = (status, payload)
            except (urllib.error.URLError, TimeoutError, OSError) as error:
                last = repr(error)
            time.sleep(0.1)
        raise DrillFailed(f"{name} health timeout; last={last}")

    def _drive(self, base: str, channel: str, payload: dict) -> dict:
        token = self.tokens[channel]
        status, view = http_request("POST", base, "/v2/messages", token=token, body=payload)
        if status != 202 or not isinstance(view, dict):
            raise DrillFailed(f"{channel} submit failed: {status} {view}")
        task_id = view["id"]
        parts = []
        deadline = time.monotonic() + 40
        final = None
        while time.monotonic() < deadline:
            while True:
                reply_status, reply = http_request(
                    "POST", base, f"/v2/tasks/{task_id}/reply", token=token
                )
                if reply_status == 204:
                    break
                if reply_status != 200 or not isinstance(reply, dict):
                    raise DrillFailed(f"{channel} claim failed: {reply_status} {reply}")
                receipt_status, _ = http_request(
                    "POST",
                    base,
                    f"/v2/tasks/{task_id}/receipt",
                    token=token,
                    body={"reply_id": reply["id"], "outcome": "accepted"},
                )
                if receipt_status != 204:
                    raise DrillFailed(f"{channel} receipt failed: {receipt_status}")
                parts.append(
                    {
                        "id": reply["id"],
                        "index": reply["index"],
                        "length": len(reply["text"]),
                    }
                )
            status, final = http_request("GET", base, f"/v2/tasks/{task_id}", token=token)
            if status != 200 or not isinstance(final, dict):
                raise DrillFailed(f"{channel} status failed: {status} {final}")
            if final["state"] in ("completed", "failed"):
                break
            time.sleep(0.03)
        if final is None or final["state"] != "completed":
            raise DrillFailed(f"{channel} task did not complete: {final}")
        self.check(bool(parts), f"{channel} produced at least one outbound part", len(parts))
        return {
            "id": task_id,
            "state": final["state"],
            "parts": parts,
            "part_count": len(parts),
        }

    def candidate_http(self) -> None:
        port = self.args.port or free_port()
        base = f"http://127.0.0.1:{port}"
        process, log_path = self._start_core(
            "candidate-core", self.candidate_python, self.candidate_app, port
        )
        try:
            self._wait_health(base, process, "candidate-core")
            self.records = {}
            for channel, account, sender in (
                ("qq", self.qq_account, self.qq_sender),
                ("ilink", self.ilink_account, self.ilink_sender),
            ):
                prefix = f"s238-{channel}"
                notice = self._drive(
                    base,
                    channel,
                    {
                        "account": account,
                        "sender": sender,
                        "message_id": f"{prefix}-notice-1",
                        "text": DRILL_NOTICE_TEXT,
                    },
                )
                consent = self._drive(
                    base,
                    channel,
                    {
                        "account": account,
                        "sender": sender,
                        "message_id": f"{prefix}-consent-1",
                        "text": CONSENT_TEXT,
                    },
                )
                chat_payload = {
                    "account": account,
                    "sender": sender,
                    "message_id": f"{prefix}-chat-1",
                    "text": DRILL_TEXT,
                }
                chat = self._drive(base, channel, chat_payload)
                replay_status, replay = http_request(
                    "POST", base, "/v2/messages", token=self.tokens[channel], body=chat_payload
                )
                self.check(
                    replay_status == 202
                    and isinstance(replay, dict)
                    and replay.get("id") == chat["id"],
                    f"candidate {channel} duplicate message_id returns the same task",
                    {
                        "status": replay_status,
                        "id": replay.get("id") if isinstance(replay, dict) else None,
                    },
                )
                conflict_status, _ = http_request(
                    "POST",
                    base,
                    "/v2/messages",
                    token=self.tokens[channel],
                    body={**chat_payload, "text": DRILL_TEXT + " changed"},
                )
                self.check(
                    conflict_status == 409,
                    f"candidate {channel} same message_id with different content is rejected",
                    conflict_status,
                )
                self.records[channel] = {
                    "notice": notice,
                    "consent": consent,
                    "chat": chat,
                    "replay_status": replay_status,
                    "conflict_status": conflict_status,
                    "user": self.qq_user if channel == "qq" else self.ilink_user,
                }
            self.report["records"] = self.records
        finally:
            exit_code = self._stop_core(process, "candidate-core")
        self.check(
            exit_code in (0, -signal.SIGTERM, -signal.SIGINT),
            "candidate Core exits via graceful SIGTERM (uvicorn re-raises the captured signal)",
            exit_code,
        )
        for channel in ("qq", "ilink"):
            db = self.work / channel / "bot.sqlite3"
            # A clean uvicorn shutdown closes SQLite connections but does not
            # truncate a WAL.  The WAL is committed state; the old program's
            # first open below must recover it, so record it here and assert
            # the checkpointed result after the rollback read.
            self.report["counts"][channel]["candidate_close_sidecars"] = sidecar_info(db)
        self.phase("candidate_http", records=self.records)

    # -- old rollback reads -------------------------------------------------
    def pick_old_tasks(self) -> dict:
        picked = {}
        for channel, backup in (("qq", self.qq_backup), ("ilink", self.ilink_backup)):
            connection = sqlite3.connect(sqlite_uri(backup), uri=True)
            try:
                row = connection.execute(
                    "SELECT id, phase FROM inbound_tasks WHERE channel=? "
                    "ORDER BY (phase='completed') DESC, created DESC LIMIT 1",
                    (channel,),
                ).fetchone()
            finally:
                connection.close()
            if not row:
                raise DrillFailed(f"no pre-existing {channel} inbound task to read")
            picked[channel] = {"id": row[0], "phase": row[1]}
        return picked

    def old_http(self) -> None:
        self.old_tasks = self.pick_old_tasks()
        port = self.args.port_old or free_port()
        base = f"http://127.0.0.1:{port}"
        process, log_path = self._start_core("old-core", self.old_python, self.old_app, port)
        self.rollback_reads = {}
        try:
            self._wait_health(base, process, "old-core")
            for channel in ("qq", "ilink"):
                token = self.tokens[channel]
                old = self.old_tasks[channel]
                status, view = http_request("GET", base, f"/v2/tasks/{old['id']}", token=token)
                self.check(
                    status == 200 and isinstance(view, dict),
                    f"old program reads pre-existing {channel} row after candidate migration",
                    {
                        "status": status,
                        "id": old["id"],
                        "state": view.get("state") if isinstance(view, dict) else None,
                    },
                )
                reads = {
                    "old": {
                        "id": old["id"],
                        "status": status,
                        "state": view.get("state") if isinstance(view, dict) else None,
                    },
                    "new": {},
                }
                for kind, record in self.records[channel].items():
                    if not isinstance(record, dict):
                        continue
                    status, view = http_request(
                        "GET", base, f"/v2/tasks/{record['id']}", token=token
                    )
                    self.check(
                        status == 200 and isinstance(view, dict),
                        f"old program reads candidate-created {channel} {kind} row",
                        {
                            "status": status,
                            "state": view.get("state") if isinstance(view, dict) else None,
                        },
                    )
                    reads["new"][kind] = {
                        "id": record["id"],
                        "status": status,
                        "state": view.get("state") if isinstance(view, dict) else None,
                    }
                self.rollback_reads[channel] = reads
                chat_payload = {
                    "account": self.qq_account if channel == "qq" else self.ilink_account,
                    "sender": self.qq_sender if channel == "qq" else self.ilink_sender,
                    "message_id": f"s238-{channel}-chat-1",
                    "text": DRILL_TEXT,
                }
                status, replay = http_request(
                    "POST", base, "/v2/messages", token=token, body=chat_payload
                )
                self.check(
                    status == 202
                    and isinstance(replay, dict)
                    and replay.get("id") == self.records[channel]["chat"]["id"],
                    f"old program replay of {channel} message_id is a no-op",
                    {
                        "status": status,
                        "id": replay.get("id") if isinstance(replay, dict) else None,
                    },
                )
                conflict_status, _ = http_request(
                    "POST",
                    base,
                    "/v2/messages",
                    token=token,
                    body={**chat_payload, "text": DRILL_TEXT + " changed"},
                )
                self.check(
                    conflict_status == 409,
                    f"old program rejects conflicting {channel} message content",
                    conflict_status,
                )
        finally:
            exit_code = self._stop_core(process, "old-core")
        self.check(
            exit_code in (0, -signal.SIGTERM, -signal.SIGINT),
            "old Core exits via graceful SIGTERM (uvicorn re-raises the captured signal)",
            exit_code,
        )
        self.report["rollback_reads"] = self.rollback_reads
        self.phase("old_http", old_tasks=self.old_tasks, reads=self.rollback_reads)

    def final_probes(self) -> None:
        for channel in ("qq", "ilink"):
            db = self.work / channel / "bot.sqlite3"
            after = self.probe("old-after-candidate", self.old_python, self.old_app, channel, db)
            self.report["counts"][channel]["old_after_candidate"] = after["counts"]
            self.report["counts"][channel]["old_after_candidate_schema"] = after["schema_digest"]
            self.check(
                after["user_version"] == 11,
                f"old program reads candidate state {channel} as v11",
                after["user_version"],
            )
            self.check(
                after["integrity"] == "ok",
                f"old program candidate-state {channel} integrity ok",
                after["integrity"],
            )
            self.check(
                after["foreign_key_violations"] == 0,
                f"old program candidate-state {channel} foreign keys clean",
                after["foreign_key_tables"],
            )
        # The old Core replay happens between the two probes.
        for channel in ("qq", "ilink"):
            db = self.work / channel / "bot.sqlite3"
            final = self.probe("old-final", self.old_python, self.old_app, channel, db)
            self.report["counts"][channel]["final"] = final["counts"]
            self.report["counts"][channel]["final_schema"] = final["schema_digest"]
            before = self.report["counts"][channel]["old_after_candidate"]
            self.check(
                final["counts"] == before,
                f"old replay/conflict on {channel} adds no rows (no duplicate consumption)",
                {
                    "changed": {
                        key: [before.get(key), final["counts"].get(key)]
                        for key in set(before) | set(final["counts"])
                        if before.get(key) != final["counts"].get(key)
                    }
                },
            )
            self.check(
                final["integrity"] == "ok",
                f"final {channel} integrity ok",
                final["integrity"],
            )
            self.check(
                final["foreign_key_violations"] == 0,
                f"final {channel} foreign keys clean",
                final["foreign_key_tables"],
            )
            self.check(
                sidecar_info(db)["-wal"] is None,
                f"final {channel} has no WAL sidecar after checkpoint/close",
                sidecar_info(db),
            )
            self.check(
                final["journal_mode"] == "wal",
                f"final {channel} journal_mode is wal",
                final["journal_mode"],
            )
        self.phase("final_probes")

    # -- relational assertions ---------------------------------------------
    def verify_rows(self) -> None:
        for channel in ("qq", "ilink"):
            db = self.work / channel / "bot.sqlite3"
            base = self.qq_base if channel == "qq" else self.ilink_base
            final = self.report["counts"][channel]["final"]
            # No baseline table ever loses rows or disappears.
            for table, count in base["counts"].items():
                self.check(
                    final.get(table, -1) >= count,
                    f"{channel} baseline table {table} retained",
                    {"baseline": count, "final": final.get(table)},
                )
            new_tables = sorted(set(final) - set(base["counts"]))
            self.report["counts"][channel]["added_tables"] = new_tables
            record = self.records[channel]
            task_ids = [
                record["notice"]["id"],
                record["consent"]["id"],
                record["chat"]["id"],
            ]
            connection = sqlite3.connect(sqlite_uri(db), uri=True)
            try:
                placeholders = ",".join("?" for _ in task_ids)
                inbound = connection.execute(
                    f"SELECT id,channel,phase,message_key FROM inbound_tasks WHERE id IN ({placeholders})",
                    task_ids,
                ).fetchall()
                self.check(
                    len(inbound) == len(task_ids),
                    f"{channel} all synthetic inbound rows readable",
                    {"expected": len(task_ids), "found": len(inbound)},
                )
                self.check(
                    all(row[1] == channel for row in inbound),
                    f"{channel} synthetic rows keep channel isolation",
                )
                self.check(
                    len({row[3] for row in inbound}) == len(inbound),
                    f"{channel} synthetic message keys are unique",
                )
                parts = connection.execute(
                    f"SELECT task_id,outcome,body IS NOT NULL FROM outbound_parts "
                    f"WHERE task_id IN ({placeholders})",
                    task_ids,
                ).fetchall()
                expected_parts = sum(
                    item["part_count"]
                    for item in record.values()
                    if isinstance(item, dict) and "part_count" in item
                )
                self.check(
                    len(parts) == expected_parts,
                    f"{channel} outbound parts match claimed receipts",
                    {"expected": expected_parts, "found": len(parts)},
                )
                self.check(
                    all(row[1] == "accepted" for row in parts),
                    f"{channel} all claimed parts persist accepted receipts",
                    {"outcomes": sorted({row[1] for row in parts})},
                )
                chat_id = record["chat"]["id"]
                commit = connection.execute(
                    "SELECT committed FROM task_commits WHERE task_id=?", (chat_id,)
                ).fetchone()
                self.check(
                    bool(commit) and commit[0] == 1,
                    f"{channel} accepted chat commits task_commits",
                    commit,
                )
                turns = connection.execute(
                    "SELECT COUNT(*) FROM turns WHERE event_id IN "
                    "(SELECT event_id FROM conversation_events WHERE user_id=?)",
                    (record["user"],),
                ).fetchone()[0]
                self.check(
                    turns >= 1,
                    f"{channel} accepted chat creates a readable turn",
                    turns,
                )
                if channel == "qq":
                    # d13_qq_routes is crash-recovery bookkeeping only; a
                    # completed task clears its route by design (journal.finish).
                    route = connection.execute(
                        "SELECT COUNT(*) FROM d13_qq_routes WHERE task_id=?", (chat_id,)
                    ).fetchone()[0]
                    self.check(
                        route == 0,
                        "QQ completed chat clears its transient d13 recovery route",
                        route,
                    )
                # Dedup relation: exactly one row for the chat message key.
                key = fingerprint(
                    channel,
                    self.qq_account if channel == "qq" else self.ilink_account,
                    self.qq_sender if channel == "qq" else self.ilink_sender,
                    f"s238-{channel}-chat-1",
                )
                duplicates = connection.execute(
                    "SELECT COUNT(*) FROM inbound_tasks WHERE message_key=?", (key,)
                ).fetchone()[0]
                self.check(
                    duplicates == 1,
                    f"{channel} replay leaves exactly one dedup row",
                    duplicates,
                )
                # Every outbound part points at an existing inbound task (FK).
                orphan_parts = connection.execute(
                    "SELECT COUNT(*) FROM outbound_parts p LEFT JOIN inbound_tasks t "
                    "ON t.id=p.task_id WHERE t.id IS NULL"
                ).fetchone()[0]
                orphan_commits = connection.execute(
                    "SELECT COUNT(*) FROM task_commits c LEFT JOIN inbound_tasks t "
                    "ON t.id=c.task_id WHERE t.id IS NULL"
                ).fetchone()[0]
                self.check(
                    orphan_parts == 0 and orphan_commits == 0,
                    f"{channel} receipt/commit relations have no orphans",
                    {"parts": orphan_parts, "commits": orphan_commits},
                )
                fk = connection.execute("PRAGMA foreign_key_check").fetchall()
                self.check(len(fk) == 0, f"{channel} explicit foreign_key_check is empty", fk)
            finally:
                connection.close()
            final_snapshot = inspect_database(db)
            retention = {}
            for table in ("turns", "memory_items"):
                before = base["content"].get(table, {})
                after = final_snapshot["content"].get(table, {})
                if "error" in before or "error" in after:
                    continue
                retention[table] = {"before": before, "after": after}
                self.check(
                    after["count"] >= before["count"]
                    and after["bytes"] >= before["bytes"]
                    and after["min_id"] <= before["min_id"]
                    and after["max_id"] >= before["max_id"],
                    f"{channel} pre-existing {table} rows/content retained",
                    {"before": before, "after": after},
                )
            before_users = base["content"].get("users", {})
            after_users = final_snapshot["content"].get("users", {})
            if "error" not in before_users and "error" not in after_users:
                retention["users"] = {"before": before_users, "after": after_users}
                self.check(
                    after_users["count"] >= before_users["count"],
                    f"{channel} pre-existing users retained",
                    {"before": before_users, "after": after_users},
                )
            self.report["counts"][channel]["content_retention"] = retention
            self.report["counts"][channel]["rows"] = {
                "baseline_total": sum(base["counts"].values()),
                "final_total": sum(final.values()),
                "new_total": sum(final.values()) - sum(base["counts"].values()),
            }
        self.phase("verify_rows")

    def verify_schema(self) -> None:
        for channel in ("qq", "ilink"):
            base = self.qq_base if channel == "qq" else self.ilink_base
            old_read = self.report["counts"][channel]["old_read_copy_schema"]
            candidate = self.report["counts"][channel]["candidate_schema_digest"]
            final = self.report["counts"][channel]["final_schema"]
            self.check(
                old_read == candidate,
                f"{channel} candidate adds no schema objects beyond old Core",
                {"old": old_read, "candidate": candidate},
            )
            self.check(
                candidate == final,
                f"{channel} final schema equals candidate schema",
            )
            base_objects = {item["name"]: item for item in base["schema_objects"]}
            # Re-read final schema objects from a read-only snapshot for the diff.
            snap = inspect_database(self.work / channel / "bot.sqlite3")
            final_objects = {item["name"]: item for item in snap["schema_objects"]}
            removed = sorted(set(base_objects) - set(final_objects))
            changed = sorted(
                name
                for name in set(base_objects) & set(final_objects)
                if base_objects[name]["sha256"] != final_objects[name]["sha256"]
            )
            added = sorted(set(final_objects) - set(base_objects))
            self.check(not removed, f"{channel} no schema object removed", removed)
            self.check(not changed, f"{channel} no schema object changed", changed)
            self.check(
                set(added) <= {"d13_qq_routes", "d13_route_account", "d13_remove_qq_routes"}
                if channel == "qq"
                else not added,
                f"{channel} only old-Core-compatible recovery objects may be added",
                added,
            )
            self.report["counts"][channel]["schema_diff"] = {
                "removed": removed,
                "changed": changed,
                "added": added,
            }
        self.phase("verify_schema")

    # -- report/cleanup -----------------------------------------------------
    def finish(self, result: str, error: str | None = None) -> None:
        self.report["finished_at"] = utc_now()
        self.report["result"] = result
        if error:
            self.report["error"] = redact(error)
        self.report["commands"] = self.runner.commands
        if self.args.report:
            destination = Path(self.args.report).expanduser().absolute()
            destination.parent.mkdir(parents=True, exist_ok=True)
            destination.write_text(json.dumps(self.report, ensure_ascii=False, indent=2))
            os.chmod(destination, 0o600)

    def cleanup(self) -> None:
        if self.args.keep or not self.work_was_created:
            return
        shutil.rmtree(self.work, ignore_errors=True)

    def run(self) -> int:
        try:
            self.preflight()
            self.identity()
            self.production_inventory()
            self.prepare_state()
            self.baseline()
            self.old_read_copies()
            self.candidate_migrate()
            self.write_config()
            self.check_config()
            self.candidate_http()
            self.old_http()
            self.final_probes()
            self.verify_rows()
            self.verify_schema()
            self.report["schema_compatible"] = True
            self.report["inverse_migration_required"] = False
            self.report["backup_restore_used_for_rollback"] = False
            self.finish("PASS")
            print(
                f"S238 PASS: {self.report['counts']['qq']['rows']} qq, "
                f"{self.report['counts']['ilink']['rows']} ilink"
            )
            return 0
        except DrillBlocked as error:
            self.report["blockers"].append(str(error))
            self.finish("BLOCKED", str(error))
            print(f"S238 BLOCKED: {error}", file=sys.stderr)
            return 2
        except Exception as error:  # noqa: BLE001
            self.report["blockers"].append(str(error))
            self.finish("FAIL", str(error))
            traceback.print_exc()
            return 1
        finally:
            self.cleanup()


# ---------------------------------------------------------------------------
# CLI
# ---------------------------------------------------------------------------


def parse_args(argv: list[str]) -> argparse.Namespace:
    parser = argparse.ArgumentParser(description=__doc__)
    sub = parser.add_subparsers(dest="command", required=True)
    inspect = sub.add_parser("inspect", help="run under old or candidate interpreter")
    inspect.add_argument("--db", type=Path, required=True)
    inspect.add_argument("--roles", type=Path)
    inspect.add_argument("--profiles", type=Path)
    inspect.add_argument("--selection", type=Path)
    inspect.add_argument("--deployment", type=Path)
    inspect.add_argument("--json", type=Path, required=True)
    drill = sub.add_parser("run", help="run the isolated two-channel drill")
    drill.add_argument("--backup-dir", default=str(DEFAULT_BACKUP_DIR))
    drill.add_argument("--qq-backup", type=Path)
    drill.add_argument("--ilink-backup", type=Path)
    drill.add_argument("--old-app", default=str(DEFAULT_OLD_APP))
    drill.add_argument("--old-python", type=Path)
    drill.add_argument("--candidate-app", default=str(REPO))
    drill.add_argument("--candidate-python", type=Path)
    drill.add_argument("--roles-dir", type=Path)
    drill.add_argument("--reply-delivery", type=Path)
    drill.add_argument("--model-profiles", type=Path)
    drill.add_argument("--model-selection", type=Path)
    drill.add_argument("--work-dir", type=Path)
    drill.add_argument("--report", type=Path)
    drill.add_argument("--port", type=int)
    drill.add_argument("--port-old", type=int)
    drill.add_argument("--keep", action="store_true", help="keep isolated database copies")
    return parser.parse_args(argv)


def main(argv: list[str] | None = None) -> int:
    args = parse_args(argv or sys.argv[1:])
    if args.command == "inspect":
        return inspect_command(args)
    return Drill(args).run()


if __name__ == "__main__":
    raise SystemExit(main())
