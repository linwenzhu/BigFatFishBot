"""Upgrade a dedicated V2 copy and report counts without opening a production file for write."""

import argparse
import asyncio
import json
import sqlite3
from contextlib import closing
from pathlib import Path

from bigfatfish.files import backup_database, read_private
from bigfatfish.store import Store
from bigfatfish.unified.cli import state_directory

DOMAINS = (
    "users",
    "persona_grants",
    "persona_selection",
    "turns",
    "memory",
    "memory_items",
    "plot_discoveries",
    "director_state",
    "quality_feedback",
    "usage",
    "model_daily",
    "network_daily",
)


def inspect(db):
    with closing(sqlite3.connect(db.as_uri() + "?mode=ro", uri=True)) as connection:
        version = connection.execute("PRAGMA user_version").fetchone()[0]
        existing = {
            row[0]
            for row in connection.execute("SELECT name FROM sqlite_master WHERE type='table'")
        }
        values = {
            table: connection.execute(f"SELECT count(*) FROM {table}").fetchone()[0]
            for table in DOMAINS
            if table in existing
        }
        integrity = connection.execute("PRAGMA quick_check").fetchall() == [("ok",)]
        foreign = len(connection.execute("PRAGMA foreign_key_check").fetchall())
    if not integrity or foreign:
        raise ValueError("独立 SQLite 副本未通过完整性验证")
    return {
        "version": version,
        "counts": values,
        "integrity": integrity,
        "foreign_key_violations": foreign,
    }


async def run():
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument("source", type=Path, help="独立 V2 Core 目录")
    parser.add_argument("destination", type=Path, help="全新、空的独立 V2 Core 目录")
    parser.add_argument("--restore-v9", action="store_true", help="只复制原始 v9，不实施迁移")
    args = parser.parse_args()
    source = args.source.absolute()
    if read_private(source / ".bigfatfish-v2") != "core" or source.is_symlink():
        raise ValueError("来源须是独立 V2 Core")
    destination = state_directory(args.destination, "core") / "bot.sqlite3"
    backup_database(source / "bot.sqlite3", destination)
    baseline = inspect(destination)
    if args.restore_v9:
        if baseline["version"] != 9:
            raise ValueError("回滚输入必须是未经升级的 v9 快照")
    else:
        async with Store.open(destination):
            pass
    migrated = inspect(destination)
    if any(migrated["counts"].get(key) != value for key, value in baseline["counts"].items()):
        raise ValueError("试验迁移前后的业务表记录数不一致")
    print(
        json.dumps(
            {"before": baseline, "after": migrated, "rollback": "original SQLite remains available"}
        )
    )


if __name__ == "__main__":
    asyncio.run(run())
