#!/usr/bin/env python3
"""Read-only production preflight, authoritative-database backup and a real
isolated Legacy probe for the D16 candidate.

Nothing here writes to production.  The probe copies the authoritative QQ/iLink
databases with the SQLite backup API into a private temp root, starts the
candidate Core on a loopback test port, logs in with the local admin key and
asserts the effective runtime is Legacy.  Secrets are read from the local env
and never printed.
"""

from __future__ import annotations

import argparse
import hashlib
import json
import os
import plistlib
import shutil
import sqlite3
import subprocess
import sys
import tempfile
import time
import urllib.request
from datetime import datetime
from pathlib import Path

D14 = Path.home() / "Library/Application Support/BigFatFishBot-D14/3614b03"
PROBE_PORT = 18899
EXPECTED_TABLES = {"users", "turns", "inbound_tasks", "outbound_parts", "task_commits"}
LABELS = ("core", "qq", "ilink")


def check(name: str, ok: bool, detail: str = "") -> dict:
    print(("PASS" if ok else "FAIL"), name, detail)
    if not ok:
        raise SystemExit(1)
    return {"label": name, "ok": True, "detail": detail}


def read_private_env(path: Path) -> dict[str, str]:
    for candidate in (path, path.parent / "core.env"):
        if candidate.is_file():
            values = {}
            for line in candidate.read_text().splitlines():
                line = line.strip()
                if not line or line.startswith("#") or "=" not in line:
                    continue
                key, raw = line.split("=", 1)
                values[key.strip()] = raw.strip().strip('"').strip("'")
            return values
    return {}


def sqlite_readonly(path: Path) -> sqlite3.Connection:
    if not path.is_file() or path.is_symlink():
        raise SystemExit(f"FAIL: authoritative database is not a regular file: {path}")
    connection = sqlite3.connect(f"file:{path}?mode=ro", uri=True)
    connection.execute("PRAGMA query_only=ON")
    return connection


def database_profile(path: Path) -> dict:
    connection = sqlite_readonly(path)
    try:
        tables = {
            name
            for (name,) in connection.execute("SELECT name FROM sqlite_master WHERE type='table'")
        }
        missing = EXPECTED_TABLES - tables
        if missing:
            raise SystemExit(f"FAIL: {path} missing tables: {sorted(missing)}")
        integrity = connection.execute("PRAGMA integrity_check").fetchone()[0]
        if integrity != "ok":
            raise SystemExit(f"FAIL: {path} integrity={integrity}")
        foreign = connection.execute("PRAGMA foreign_key_check").fetchall()
        if foreign:
            raise SystemExit(f"FAIL: {path} foreign key violations: {len(foreign)}")
        schema = connection.execute("PRAGMA user_version").fetchone()[0]
        counts = {
            table: connection.execute(f"SELECT count(*) FROM {table}").fetchone()[0]
            for table in ("users", "turns", "inbound_tasks", "outbound_parts")
        }
        identity = hashlib.sha256(
            json.dumps([schema, counts], sort_keys=True).encode()
        ).hexdigest()[:16]
        return {
            "path": str(path),
            "schema": schema,
            "counts": counts,
            "identity": identity,
            "integrity": integrity,
        }
    finally:
        connection.close()


def backup_database(source: Path, target: Path) -> dict:
    target.parent.mkdir(parents=True, exist_ok=True, mode=0o700)
    if target.exists():
        raise SystemExit(f"FAIL: backup target exists: {target}")
    destination = sqlite3.connect(target)
    source_conn = sqlite_readonly(source)
    try:
        source_conn.backup(destination)
        # A standalone backup must not carry WAL sidecars: rollback tooling
        # treats a sidecar as an ambiguous/incomplete state.
        destination.execute("PRAGMA journal_mode=DELETE")
        destination.commit()
    finally:
        source_conn.close()
        destination.close()
    for suffix in ("-wal", "-shm"):
        sidecar = target.with_name(target.name + suffix)
        if sidecar.exists():
            sidecar.unlink()
    os.chmod(target, 0o600)
    profile = database_profile(target)
    if profile["counts"] != database_profile(source)["counts"]:
        raise SystemExit(f"FAIL: backup row counts differ for {source}")
    return profile


def render_plists(candidate: Path, app: Path, state: Path, node: Path) -> list[Path]:
    out = candidate / "launchd"
    out.mkdir(parents=True, exist_ok=True, mode=0o700)
    rendered = []
    for label in LABELS:
        source = D14 / f"state/{label}.plist"
        if not source.is_file():
            raise SystemExit(f"FAIL: production plist missing: {source}")
        data = plistlib.loads(source.read_bytes())
        rewritten = []
        for part in data.get("ProgramArguments", []):
            if part.endswith("/.venv/bin/python"):
                part = str(app / ".venv/bin/python")
            elif part.endswith("unified-ops.py"):
                part = str(app / "scripts/unified-ops.py")
            elif part.endswith("/state/services.json"):
                part = str(state / "services.json")
            rewritten.append(part)
        data["ProgramArguments"] = rewritten
        data["WorkingDirectory"] = str(state)
        env = data.setdefault("EnvironmentVariables", {})
        env.update(
            {
                "DATA_DIR": str(state),
                "AGENT_RUNTIME": "legacy",
                "PI_RUNTIME_ENABLED": "true",
                "PI_WORKER_COMMAND": str(node),
                "PI_WORKER_SCRIPT": str(app / "runtimes/pi/src/main.ts"),
                "PATH": "/opt/homebrew/bin:/usr/bin:/bin:/usr/sbin:/sbin",
            }
        )
        data["Label"] = f"com.bigfatfishbot.d16.{label}"
        target = out / f"com.bigfatfishbot.d16.{label}.plist"
        target.write_bytes(plistlib.dumps(data))
        os.chmod(target, 0o600)
        rendered.append(target)
    return rendered


def verify_plists(candidate: Path, app: Path, state: Path) -> None:
    for label in LABELS:
        path = candidate / "launchd" / f"com.bigfatfishbot.d16.{label}.plist"
        data = plistlib.loads(path.read_bytes())
        args = data.get("ProgramArguments", [])
        for part in args:
            if part.startswith("/") and not Path(part).exists():
                raise SystemExit(f"FAIL: plist {label} references missing path: {part}")
        env = data.get("EnvironmentVariables", {})
        check(f"plist_{label}_runtime_legacy", env.get("AGENT_RUNTIME") == "legacy")
        check(f"plist_{label}_pi_capable", env.get("PI_RUNTIME_ENABLED") == "true")
        check(
            f"plist_{label}_worker",
            env.get("PI_WORKER_SCRIPT") == str(app / "runtimes/pi/src/main.ts"),
        )
        check(f"plist_{label}_data_dir", env.get("DATA_DIR") == str(state))
        check(f"plist_{label}_label", data.get("Label") == f"com.bigfatfishbot.d16.{label}")


def write_state(candidate: Path, app: Path, services: dict, dual: dict) -> None:
    state = candidate / "state"
    state.mkdir(parents=True, exist_ok=True, mode=0o700)
    candidate_services = dict(services)
    candidate_services.update(
        admin_dist=str(app / "web/dist"), dual_config=str(state / "dual.json")
    )
    (state / "services.json").write_text(json.dumps(candidate_services, indent=2))
    (state / "dual.json").write_text(json.dumps(dual, indent=2))
    os.chmod(state / "services.json", 0o600)
    os.chmod(state / "dual.json", 0o600)


def legacy_probe(candidate: Path, app: Path, services: dict, dual: dict) -> dict:
    """Start candidate Core in a private copy and assert effective=legacy."""
    env_values = read_private_env(D14 / "state/core.env")
    admin_key = env_values.get("BFF_V2_ADMIN_KEY", "")
    if not admin_key:
        raise SystemExit("FAIL: local admin key unavailable for probe")
    work = Path(tempfile.mkdtemp(prefix="d16-legacy-probe-"))
    try:
        state = work / "state"
        state.mkdir(mode=0o700)
        roots = {}
        for channel in ("qq", "ilink"):
            source_root = Path(dual[channel])
            source = source_root / "bot.sqlite3"
            target_root = work / channel
            target_root.mkdir(mode=0o700)
            roots[channel] = str(target_root)
            backup_database(source, target_root / "bot.sqlite3")
            marker = target_root / ".bigfatfish-v2"
            marker.write_text("core")
            os.chmod(marker, 0o600)
        probe_dual = dict(dual)
        probe_dual["qq"] = roots["qq"]
        probe_dual["ilink"] = roots["ilink"]
        artifact = json.loads((app / "ARTIFACT.json").read_text())
        probe_dual["release"] = artifact["git_sha"]
        probe_env = dict(env_values)
        probe_env.update(
            {
                "DATA_DIR": str(state),
                "PERSONA_DIR": env_values.get("PERSONA_DIR", str(D14 / "roles")),
                "PLOT_DIR": env_values.get("PLOT_DIR", ""),
                "MODEL_SELECTION_FILE": str(work / "model-selection.json"),
                "MODEL_PROFILES_FILE": str(work / "model-profiles.json"),
                "AGENT_RUNTIME": "legacy",
                "PI_RUNTIME_ENABLED": "true",
            }
        )
        (work / "core.env").write_text(
            "\n".join(f'{key}="{value}"' for key, value in probe_env.items()) + "\n"
        )
        os.chmod(work / "core.env", 0o600)
        shutil.copy(D14 / "state/model-selection.json", work / "model-selection.json")
        shutil.copy(D14 / "state/model-profiles.json", work / "model-profiles.json")
        os.chmod(work / "model-selection.json", 0o600)
        os.chmod(work / "model-profiles.json", 0o600)
        probe_services = dict(services)
        probe_services.update(
            release=artifact["git_sha"],
            core_url=f"http://127.0.0.1:{PROBE_PORT}",
            dual_config=str(work / "dual.json"),
            admin_dist=str(app / "web/dist"),
        )
        (work / "services.json").write_text(json.dumps(probe_services))
        (work / "dual.json").write_text(json.dumps(probe_dual))
        os.chmod(work / "services.json", 0o600)
        os.chmod(work / "dual.json", 0o600)
        launch = [
            str(app / ".venv/bin/python"),
            str(app / "scripts/unified-ops.py"),
            "--config",
            str(work / "services.json"),
            "run",
            "core",
        ]
        env = {
            key: os.environ[key] for key in ("HOME", "PATH", "LANG", "TMPDIR") if key in os.environ
        }
        env["BFF_V2_ADMIN_KEY"] = admin_key
        log = (work / "core.log").open("wb")
        process = subprocess.Popen(
            launch, cwd=str(work), env=env, stdout=log, stderr=subprocess.STDOUT
        )
        try:
            deadline = time.monotonic() + 45
            health = None
            while time.monotonic() < deadline:
                try:
                    with urllib.request.urlopen(
                        f"http://127.0.0.1:{PROBE_PORT}/health", timeout=1
                    ) as response:
                        health = response.status
                        break
                except OSError:
                    time.sleep(0.5)
            if health != 200:
                log.flush()
                print("probe root:", work, "exit:", process.poll(), file=sys.stderr)
                text = (work / "core.log").read_text(errors="replace")[-1200:]
                print("probe log tail:\n" + text, file=sys.stderr)
                raise SystemExit("FAIL: candidate Core did not become healthy")
            request = urllib.request.Request(
                f"http://127.0.0.1:{PROBE_PORT}/v2/admin/login",
                data=json.dumps({"credential": admin_key}).encode(),
                headers={
                    "Content-Type": "application/json",
                    "Origin": f"http://127.0.0.1:{PROBE_PORT}",
                },
            )
            with urllib.request.urlopen(request, timeout=5) as response:
                cookie = response.headers.get("Set-Cookie", "")
            runtime_request = urllib.request.Request(
                f"http://127.0.0.1:{PROBE_PORT}/v2/admin/runtime",
                headers={"Cookie": cookie, "Origin": f"http://127.0.0.1:{PROBE_PORT}"},
            )
            with urllib.request.urlopen(runtime_request, timeout=5) as response:
                runtime = json.loads(response.read())
            check("probe_health", health == 200)
            models_request = urllib.request.Request(
                f"http://127.0.0.1:{PROBE_PORT}/v2/admin/models",
                headers={"Cookie": cookie, "Origin": f"http://127.0.0.1:{PROBE_PORT}"},
            )
            with urllib.request.urlopen(models_request, timeout=5) as response:
                models = json.loads(response.read())
            check(
                "probe_active_model",
                models.get("active") == "deepseek",
                str(models.get("active")),
            )
            check(
                "probe_effective_legacy",
                runtime.get("active") == "legacy",
                str(runtime.get("active")),
            )
            if "effective" in runtime:
                check(
                    "probe_effective_field",
                    runtime["effective"] == "legacy",
                    str(runtime["effective"]),
                )
            return {"runtime": runtime, "health": health}
        finally:
            process.terminate()
            try:
                process.wait(timeout=15)
            except subprocess.TimeoutExpired:
                process.kill()
                process.wait()
            log.close()
    finally:
        if not os.environ.get("D16_KEEP_PROBE"):
            shutil.rmtree(work, ignore_errors=True)


def main(argv: list[str] | None = None) -> int:
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument("--candidate", type=Path, required=True)
    parser.add_argument("--staging", type=Path)
    parser.add_argument("--backup-dir", type=Path)
    parser.add_argument("--skip-probe", action="store_true")
    parser.add_argument("--output", type=Path)
    args = parser.parse_args(argv)
    candidate = args.candidate.expanduser().absolute()
    app = candidate / "app"
    # The candidate artifact is frozen read-only; generated state and plists go
    # to a separate writable staging root outside the artifact.
    staging = (
        args.staging.expanduser().absolute()
        if args.staging
        else candidate.parent / f"{candidate.name}-staging"
    )
    state = staging / "state"
    staging.mkdir(parents=True, exist_ok=True, mode=0o700)
    services_path = D14 / "state/services.json"
    dual_path = D14 / "state/dual.json"
    services = json.loads(services_path.read_text())
    dual = json.loads(dual_path.read_text())
    result: dict = {"candidate": str(candidate), "production": str(D14), "checks": []}
    selection_file = D14 / "state/model-selection.json"
    selection_data = json.loads(selection_file.read_text()) if selection_file.is_file() else {}
    result["production_model_profile"] = selection_data.get("profile_id")
    result["checks"].append(
        check(
            "production_model_profile",
            selection_data.get("profile_id") == "deepseek",
            str(selection_data.get("profile_id")),
        )
    )
    result["checks"].append(check("candidate_app", app.is_dir(), str(app)))
    result["checks"].append(check("candidate_artifact", (app / "ARTIFACT.json").is_file()))
    artifact = (
        json.loads((app / "ARTIFACT.json").read_text()) if (app / "ARTIFACT.json").is_file() else {}
    )
    result["artifact"] = artifact
    node = Path("/opt/homebrew/bin/node")
    version = subprocess.check_output([str(node), "--version"], text=True).strip()
    major, minor, patch = (int(part) for part in version.lstrip("v").split("."))
    result["checks"].append(check("node_version", (major, minor, patch) >= (22, 19, 0), version))
    sdk = app / "runtimes/pi/node_modules/@earendil-works/pi-agent-core/package.json"
    sdk_data = json.loads(sdk.read_text()) if sdk.is_file() else {}
    result["checks"].append(
        check("pi_agent_core", sdk_data.get("version") == "1.8.0", str(sdk_data.get("version")))
    )

    # 1. Authoritative databases come from the real dual.json, never a guessed path.
    result["databases"] = {}
    for channel in ("qq", "ilink"):
        root = Path(dual[channel])
        db = root / "bot.sqlite3"
        profile = database_profile(db)
        result["databases"][channel] = profile
        result["checks"].append(
            check(
                f"db_{channel}",
                profile["schema"] > 0 and profile["integrity"] == "ok",
                f"v{profile['schema']} {profile['identity']}",
            )
        )

    # 2. Unique backup with SQLite backup API, verified against the source.
    backup_dir = args.backup_dir or (
        Path.home()
        / "Library/Application Support/BigFatFishBot-D16/backups"
        / candidate.name
        / datetime.now().strftime("%Y%m%d-%H%M%S")
    )
    backup_dir.mkdir(parents=True, exist_ok=True, mode=0o700)
    os.chmod(backup_dir, 0o700)
    result["backups"] = {}
    for channel in ("qq", "ilink"):
        source = Path(dual[channel]) / "bot.sqlite3"
        profile = backup_database(source, backup_dir / f"{channel}-bot.sqlite3")
        result["backups"][channel] = profile
        result["checks"].append(
            check(
                f"backup_{channel}",
                profile["integrity"] == "ok",
                str(backup_dir / f"{channel}-bot.sqlite3"),
            )
        )

    # 3. Candidate state and plists, verified against actual paths/env.
    write_state(staging, app, services, dual)
    render_plists(staging, app, state, node)
    verify_plists(staging, app, state)
    selection = state / "agent-runtime.json"
    result["checks"].append(
        check(
            "shared_selection_legacy",
            not selection.exists() or json.loads(selection.read_text()).get("active") == "legacy",
            str(selection),
        )
    )

    # 4. Real isolated Legacy probe with copied databases, candidate code and
    #    candidate web dist.  Production is never touched.
    if not args.skip_probe:
        probe = legacy_probe(candidate, app, services, dual)
        result["probe"] = {"health": probe["health"], "runtime": probe["runtime"]}

    output = args.output or staging / "verify/DEPLOY-PREFLIGHT.json"
    output.parent.mkdir(parents=True, exist_ok=True)
    output.write_text(json.dumps(result, indent=2, ensure_ascii=False))
    print("PREFLIGHT PASS", output)
    return 0


if __name__ == "__main__":
    raise SystemExit(main())
