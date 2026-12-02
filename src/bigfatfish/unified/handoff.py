"""Offline adoption and rollback checks for approved service handoffs."""

import argparse
import json
import os
import sqlite3
from contextlib import closing
from pathlib import Path

from ..cli import instance_lock
from ..files import atomic_write, backup_database, private_dir, read_private
from .journal import KEY_TTL
from .migration import backup_ilink, check, global_differences, readonly


def pending(path: Path) -> int:
    with closing(readonly(path)) as db:
        return db.execute(
            "SELECT count(*) FROM inbound_tasks WHERE phase IN ('received','processing')"
        ).fetchone()[0]


def quarantine_wechat(path: Path) -> int:
    """An old poller must not replay a WeChat event already handed to the gateway."""
    with closing(sqlite3.connect(path)) as db, db:
        db.execute("BEGIN IMMEDIATE")
        active = [
            row[0]
            for row in db.execute(
                """SELECT t.id FROM inbound_tasks t WHERE t.phase='processing' AND t.channel='ilink'
                   AND EXISTS(SELECT 1 FROM outbound_parts p WHERE p.task_id=t.id
                              AND p.outcome IN ('accepted','unknown','sending'))"""
            )
        ]
        for identifier in active:
            db.execute(
                """INSERT OR IGNORE INTO seen SELECT message_key,strftime('%s','now')+?
                   FROM inbound_tasks WHERE id=? OR batch_id=?""",
                (KEY_TTL, identifier, identifier),
            )
            db.execute(
                """UPDATE inbound_tasks SET phase='unknown',payload=NULL,updated=strftime('%s','now')
                   WHERE (id=? OR batch_id=?) AND phase='processing'""",
                (identifier, identifier),
            )
            db.execute(
                """UPDATE outbound_parts SET body=NULL, outcome=CASE
                   WHEN outcome='ready' THEN 'cancelled' WHEN outcome='sending' THEN 'unknown'
                   ELSE outcome END WHERE task_id=?""",
                (identifier,),
            )
            db.execute("UPDATE task_commits SET proposal=NULL WHERE task_id=?", (identifier,))
        return len(active)


def handoff(qq_root: Path, wx_root: Path, destination: Path, action: str) -> dict:
    qq_root, wx_root = (private_dir(path.resolve(strict=True)) for path in (qq_root, wx_root))
    qq, wx = qq_root / "bot.sqlite3", wx_root / "bot.sqlite3"
    destination = destination.resolve()
    if qq.samefile(wx) or any(destination.is_relative_to(path) for path in (qq_root, wx_root)):
        raise ValueError("备份需要单独目录及两个独立数据库")
    with instance_lock(qq_root), instance_lock(wx_root):
        if pending(qq) or (action == "adopt" and pending(wx)):
            raise ValueError("仍有待处理任务，请先排空并核对回执")
        if action == "adopt" and any(global_differences(qq, wx).values()):
            raise ValueError("全局人格配置存在差异，需要先审核权威配置")
        marker = wx_root / ".bigfatfish-v2"
        if marker.exists() and read_private(marker, limit=64) != "core":
            raise ValueError("微信数据库目录用途不匹配")
        destination.mkdir(mode=0o700)
        results = {}
        for name, path in (("qq", qq), ("ilink", wx)):
            target = destination / f"{name}-v11.sqlite3"
            backup_database(path, target)
            results[name] = len(check(path, target)["rows"])
        bindings = backup_ilink(wx_root, private_dir(destination / "wechat"))
        if action == "adopt":
            if not marker.exists():
                atomic_write(marker, "core")
            quarantined = 0
        else:
            quarantined = quarantine_wechat(wx)
        return {"verified_tables": results, "binding_backup": bindings, "quarantined": quarantined}


def main():
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument("action", choices=("adopt", "rollback"))
    parser.add_argument("--qq-root", type=Path, required=True)
    parser.add_argument("--ilink-root", type=Path, required=True)
    parser.add_argument("--backup", type=Path, required=True)
    args = parser.parse_args()
    os.umask(0o077)
    try:
        report = handoff(args.qq_root, args.ilink_root, args.backup, args.action)
    except (OSError, ValueError, sqlite3.Error) as error:
        raise SystemExit(f"离线交接未完成 · {type(error).__name__}") from None
    print(json.dumps(report, ensure_ascii=False))


if __name__ == "__main__":
    main()
