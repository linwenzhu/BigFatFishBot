#!/usr/bin/env python3
"""Reconcile approved writing material in the two local authoritative stores."""

import argparse
import asyncio
import json
import sqlite3
import time
from collections import Counter
from contextlib import closing
from datetime import datetime
from pathlib import Path
from zoneinfo import ZoneInfo

from bigfatfish.cli import instance_lock
from bigfatfish.daily_writing.provider import WritingProvider
from bigfatfish.daily_writing.repository import apply_reconciliation, plan_reconciliation
from bigfatfish.daily_writing.settings import DailySettings
from bigfatfish.files import atomic_write, read_private
from bigfatfish.settings import Settings


def connect(path: Path, *, readonly=False):
    if path.is_symlink() or not path.is_file():
        raise ValueError("authoritative_database_unavailable")
    address = path.absolute().as_uri() + ("?mode=ro" if readonly else "?mode=rw")
    db = sqlite3.connect(address, timeout=30, isolation_level=None, uri=True)
    db.execute("PRAGMA foreign_keys=ON")
    return db


def plan_scope(
    db,
    scope,
    *,
    now,
    retention_hours,
    role_version,
    quality_authorized=False,
    channel=None,
    profile=None,
    windows=(),
):
    return plan_reconciliation(
        db,
        scope,
        dict(
            channel=channel,
            profile=profile,
            retention=retention_hours,
            version=role_version,
            quality=quality_authorized,
            windows=tuple(tuple(window) for window in windows),
        ),
        now,
    )


def report(plans, *, apply):
    entries, totals = [], Counter()
    for plan in plans:
        if "items" not in plan or isinstance(plan["skipped"], str):
            entries.append({"skipped": plan["skipped"], "channel": plan.get("channel")})
            totals["blocked_scopes"] += 1
            continue
        by_day = {}
        for item, _ in plan["items"]:
            day = datetime.fromtimestamp(item.stamp, ZoneInfo(plan["zone"])).date().isoformat()
            by_day.setdefault(day, Counter())[
                f"v{item.version}:{item.granularity}:{item.kind}:{item.side}"
            ] += 1
        counts = dict(
            planned=len(plan["items"]),
            inserted=plan["applied"],
            removed=plan["removed"],
            existing=plan["existing"],
            replaceable=len(plan["duplicates"]),
        )
        totals.update(counts)
        entries.append(
            {
                "channel": plan["channel"],
                "zone": plan["zone"],
                "partial": True,
                "by_day": by_day,
                "skipped": plan["skipped"],
                **counts,
            }
        )
    return dict(apply=apply, scopes=entries, totals=dict(totals))


async def active_profile(env_file, config, root):
    settings = Settings(_env_file=env_file, data_dir=root)
    async with WritingProvider(settings).open(config) as (profile, _):
        return profile.key


def main(argv=None):
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument("--allowlist", type=Path, required=True)
    parser.add_argument("--dual-config", type=Path, required=True)
    parser.add_argument("--core-env", type=Path)
    parser.add_argument("--apply", action="store_true")
    parser.add_argument("--output", type=Path)
    args = parser.parse_args(argv)
    if args.apply and args.core_env is None:
        parser.error("apply requires --core-env for offline verification of the active connection")
    if args.output and args.output.is_symlink():
        parser.error("report file may not be a symlink")

    roots = json.loads(read_private(args.dual_config))
    requests = json.loads(read_private(args.allowlist))["scopes"]
    paths = {channel: Path(roots[channel]) / "bot.sqlite3" for channel in ("qq", "ilink")}
    if paths["qq"].samefile(paths["ilink"]):
        parser.error("authoritative databases must be distinct")
    with closing(connect(paths["qq"], readonly=True)) as db:
        saved = db.execute("SELECT value FROM dw_config WHERE id=1").fetchone()
        config = DailySettings.model_validate_json(saved[0]) if saved else DailySettings()
    profile = (
        asyncio.run(active_profile(args.core_env, config, paths["qq"].parent))
        if args.core_env
        else None
    )
    plans = []
    for entry in requests:
        channel = entry["channel"]
        if channel not in paths:
            parser.error("invalid channel")
        bound = entry.get("profile_key")
        windows = entry.get("windows", ())
        if windows and not bound:
            parser.error("explicit historical windows must bind a provider profile")
        if profile and bound and profile != bound:
            plans.append({"channel": channel, "skipped": "profile_changed"})
            continue
        path = paths[channel]
        now = time.time()
        with closing(connect(path, readonly=True)) as db:
            plan = plan_scope(
                db,
                entry["scope"],
                now=now,
                channel=channel,
                profile=profile or bound,
                retention_hours=min(config.retention_hours, int(entry.get("retention_hours", 72))),
                role_version=int(entry.get("role_version", 0)),
                quality_authorized=entry.get("quality_writing") is True,
                windows=windows,
            )
        if args.apply:
            with instance_lock(path.parent), closing(connect(path)) as db:
                plan = apply_reconciliation(db, plan, now)
        plans.append(plan)
    output = json.dumps(report(plans, apply=args.apply), ensure_ascii=False, indent=2) + "\n"
    if args.output:
        atomic_write(args.output, output)
    print(output, end="")
    return 0


if __name__ == "__main__":
    raise SystemExit(main())
