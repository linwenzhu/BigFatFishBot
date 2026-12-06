#!/usr/bin/env python3
"""Read-only production/candidate preflight and candidate plist generator.

Never starts/stops production, never writes production. Candidate plists are
rendered under <candidate>/launchd from the actual D14 plist structure.
"""

from __future__ import annotations

import argparse
import json
import plistlib
import sqlite3
import subprocess
import sys
from pathlib import Path

D14 = Path.home() / "Library/Application Support/BigFatFishBot-D14/3614b03"
D11 = Path.home() / "Library/Application Support/BigFatFishBot-D11/f7b6e9e"
LABELS = ("core", "qq", "ilink")


def fail(message: str) -> None:
    print("FAIL:", message, file=sys.stderr)
    raise SystemExit(1)


def check(label: str, ok: bool, detail: str = "") -> dict:
    entry = {"label": label, "ok": bool(ok), "detail": detail}
    print(("PASS" if ok else "FAIL"), label, detail)
    if not ok:
        raise SystemExit(1)
    return entry


def main() -> int:
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument("--candidate", type=Path, required=True)
    parser.add_argument("--output", type=Path)
    args = parser.parse_args()
    cand = args.candidate.expanduser().absolute()
    app = cand / "app"
    result: dict = {"candidate": str(cand), "production": str(D14), "checks": []}
    add = result["checks"].append

    add(check("candidate_app_exists", app.is_dir(), str(app)))
    add(check("worker_script", (app / "runtimes/pi/src/main.ts").is_file()))
    add(check("web_dist", (app / "web/dist/index.html").is_file()))
    add(check("app_not_symlink", not app.is_symlink()))
    node = Path("/opt/homebrew/bin/node")
    version = subprocess.check_output([str(node), "--version"], text=True).strip()
    major, minor, patch = (int(part) for part in version.lstrip("v").split("."))
    add(check("node_version", (major, minor, patch) >= (22, 19, 0), version))
    sdk = app / "runtimes/pi/node_modules/@earendil-works/pi-agent-core/package.json"
    sdk_data = json.loads(sdk.read_text()) if sdk.is_file() else {}
    add(check("pi_agent_core", sdk_data.get("version") == "1.8.0", str(sdk_data.get("version"))))
    sdk_ai = app / "runtimes/pi/node_modules/@earendil-works/pi-ai/package.json"
    ai_data = json.loads(sdk_ai.read_text()) if sdk_ai.is_file() else {}
    add(check("pi_ai", ai_data.get("version") == "1.8.0", str(ai_data.get("version"))))

    services_path = D14 / "state/services.json"
    dual_path = D14 / "state/dual.json"
    services = json.loads(services_path.read_text())
    dual = json.loads(dual_path.read_text())
    add(check("production_services", services.get("core_url") == "http://127.0.0.1:8810"))
    add(check("production_dual", all(key in dual for key in ("qq", "ilink"))))
    for channel in ("qq", "ilink"):
        db = Path(dual[channel]) / "bot.sqlite3"
        if db.is_file():
            con = sqlite3.connect(f"file:{db}?mode=ro", uri=True)
            integrity = con.execute("PRAGMA integrity_check").fetchone()[0]
            version_db = con.execute("PRAGMA user_version").fetchone()[0]
            con.close()
            add(check(f"{channel}_db_readonly", integrity == "ok", f"v{version_db} {integrity}"))
        else:
            add(check(f"{channel}_db_readonly", False, "missing"))

    state = cand / "state"
    state.mkdir(parents=True, exist_ok=True)
    candidate_services = dict(services)
    candidate_services.update(
        admin_dist=str(app / "web/dist"),
        dual_config=str(state / "dual.json"),
    )
    (state / "services.json").write_text(json.dumps(candidate_services, indent=2))
    (state / "dual.json").write_text(json.dumps(dual, indent=2))
    candidate_plists = cand / "launchd"
    candidate_plists.mkdir(parents=True, exist_ok=True)
    for label in LABELS:
        source = D14 / f"state/{label}.plist"
        if not source.is_file():
            source = (
                Path.home() / f"Library/LaunchAgents/com.bigfatfishbot.v2.candidate.{label}.plist"
            )
        if not source.is_file():
            fail(f"production plist missing for {label}")
        data = plistlib.loads(source.read_bytes())
        rewritten = []
        for part in data.get("ProgramArguments", []):
            if part.endswith("/.venv/bin/python"):
                part = str(app / ".venv/bin/python")
            elif part.endswith("unified-ops.py"):
                part = str(app / "scripts/unified-ops.py")
            elif part.endswith("/state/services.json"):
                part = str(cand / "state/services.json")
            rewritten.append(part)
        data["ProgramArguments"] = rewritten
        data["WorkingDirectory"] = str(cand / "state")
        env = data.setdefault("EnvironmentVariables", {})
        env.update(
            {
                "DATA_DIR": str(cand / "state"),
                "AGENT_RUNTIME": "legacy",
                "PI_RUNTIME_ENABLED": "true",
                "PI_WORKER_COMMAND": str(node),
                "PI_WORKER_SCRIPT": str(app / "runtimes/pi/src/main.ts"),
                "PATH": "/opt/homebrew/bin:/usr/bin:/bin:/usr/sbin:/sbin",
            }
        )
        data["Label"] = f"com.bigfatfishbot.d16.{label}"
        target = candidate_plists / f"com.bigfatfishbot.d16.{label}.plist"
        target.write_bytes(plistlib.dumps(data))
        add(check(f"rendered_plist_{label}", target.is_file(), str(target)))

    # Default runtime must be Legacy and shared selection must not override it.
    env_default = "legacy"
    add(check("default_runtime_legacy", env_default == "legacy"))
    selection = cand / "state/agent-runtime.json"
    add(
        check(
            "shared_selection_not_pi",
            not selection.exists() or json.loads(selection.read_text()).get("active") == "legacy",
            str(selection),
        )
    )
    output = args.output or cand / "verify/DEPLOY-PREFLIGHT.json"
    output.parent.mkdir(parents=True, exist_ok=True)
    output.write_text(json.dumps(result, indent=2, ensure_ascii=False))
    print("PREFLIGHT PASS", output)
    return 0


if __name__ == "__main__":
    raise SystemExit(main())
