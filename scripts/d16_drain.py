#!/usr/bin/env python3
"""Stop intake safely, drain inbound/outbound state, and roll back on timeout.

Adapters are the only delivery path and share the intake path, so this uses a
bounded maintenance window: stop adapters, poll the authoritative databases
read-only until pending/processing/undelivered counts are zero, and restart the
adapters if the window times out.  Every step is injectable for the isolated
drill; the CLI only prints counts, never message content.
"""

from __future__ import annotations

import argparse
import json
import sqlite3
import subprocess
import sys
import time
from pathlib import Path

PENDING_PHASES = ("received", "processing")
UNDELIVERED = ("ready", "sending")


def _table_exists(connection: sqlite3.Connection, name: str) -> bool:
    row = connection.execute(
        "SELECT 1 FROM sqlite_master WHERE type='table' AND name=?", (name,)
    ).fetchone()
    return row is not None


def snapshot(path: Path) -> dict:
    path = path.expanduser().absolute()
    if not path.is_file():
        raise SystemExit(f"FATAL: database does not exist: {path}")
    connection = sqlite3.connect(f"file:{path}?mode=ro", uri=True)
    try:
        tables = {
            name
            for (name,) in connection.execute("SELECT name FROM sqlite_master WHERE type='table'")
        }
        pending = 0
        if "inbound_tasks" in tables:
            placeholders = ",".join("?" for _ in PENDING_PHASES)
            pending = connection.execute(
                f"SELECT count(*) FROM inbound_tasks WHERE phase IN ({placeholders})",
                PENDING_PHASES,
            ).fetchone()[0]
        undelivered = 0
        if "outbound_parts" in tables:
            placeholders = ",".join("?" for _ in UNDELIVERED)
            undelivered = connection.execute(
                f"SELECT count(*) FROM outbound_parts WHERE outcome IN ({placeholders})",
                UNDELIVERED,
            ).fetchone()[0]
        uncommitted = 0
        if "task_commits" in tables:
            uncommitted = connection.execute(
                "SELECT count(*) FROM task_commits WHERE committed=0 AND proposal IS NOT NULL"
            ).fetchone()[0]
        daily_generating = 0
        daily_in_flight = 0
        if "dw_jobs" in tables:
            daily_generating = connection.execute(
                "SELECT count(*) FROM dw_jobs WHERE status='generating'"
            ).fetchone()[0]
        if "dw_parts" in tables:
            daily_in_flight = connection.execute(
                "SELECT count(*) FROM dw_parts WHERE outcome IN ('leased','sending')"
            ).fetchone()[0]
        schema = connection.execute("PRAGMA user_version").fetchone()[0]
        integrity = connection.execute("PRAGMA integrity_check").fetchone()[0]
        return {
            "database": str(path),
            "schema": schema,
            "integrity": integrity,
            "pending": pending,
            "undelivered": undelivered,
            "uncommitted": uncommitted,
            "daily_generating": daily_generating,
            "daily_in_flight": daily_in_flight,
            "empty": not any(
                (pending, undelivered, uncommitted, daily_generating, daily_in_flight)
            ),
        }
    finally:
        connection.close()


def drain(
    databases: list[Path],
    *,
    stop_adapters,
    start_adapters,
    timeout: float = 120.0,
    interval: float = 2.0,
    clock=time.monotonic,
    sleep=time.sleep,
) -> dict:
    stop_adapters()
    deadline = clock() + timeout
    attempts = 0
    while True:
        attempts += 1
        states = [snapshot(path) for path in databases]
        if all(state["empty"] for state in states):
            return {"ok": True, "attempts": attempts, "states": states}
        if clock() >= deadline:
            start_adapters()
            return {
                "ok": False,
                "reason": "drain_timeout",
                "attempts": attempts,
                "states": states,
                "adapters_restarted": True,
            }
        sleep(interval)


def _command(spec: str):
    def run() -> None:
        result = subprocess.run(spec, shell=True, capture_output=True, text=True)
        if result.returncode != 0:
            raise SystemExit(f"FATAL: adapter command failed ({result.returncode}): {spec}")

    return run


def main(argv: list[str] | None = None) -> int:
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument("--db", type=Path, action="append", required=True)
    parser.add_argument("--stop-cmd", required=True)
    parser.add_argument("--start-cmd", required=True)
    parser.add_argument("--timeout", type=float, default=120.0)
    parser.add_argument("--interval", type=float, default=2.0)
    parser.add_argument("--output", type=Path)
    args = parser.parse_args(argv)
    try:
        report = drain(
            args.db,
            stop_adapters=_command(args.stop_cmd),
            start_adapters=_command(args.start_cmd),
            timeout=args.timeout,
            interval=args.interval,
        )
    except SystemExit as error:
        print(error, file=sys.stderr)
        return 2
    print(json.dumps(report, ensure_ascii=False, indent=2))
    if args.output:
        args.output.write_text(json.dumps(report, ensure_ascii=False, indent=2))
    return 0 if report["ok"] else 1


if __name__ == "__main__":
    raise SystemExit(main())
