"""Rehearse split-store adoption using consistent copies and no gateway connection."""

import argparse
import asyncio
import json
import os
import sqlite3
import stat
from contextlib import closing
from pathlib import Path

from ..database import MODEL_METER_SCHEMA
from ..files import atomic_write, backup_database, private_dir
from ..store import Store
from .directory import QQ_RECOVERY


def readonly(path: Path):
    return sqlite3.connect(path.resolve(strict=True).as_uri() + "?mode=ro", uri=True)


def table_name(name):
    return '"' + name.replace('"', '""') + '"'


def check(path: Path, compare: Path | None = None) -> dict:
    with closing(readonly(path)) as handle:
        version = handle.execute("PRAGMA user_version").fetchone()[0]
        if version != 11 or handle.execute("PRAGMA integrity_check").fetchone() != ("ok",):
            raise ValueError("需要完整的 SQLite v11 数据库")
        if handle.execute("PRAGMA foreign_key_check").fetchone():
            raise ValueError("数据库外键异常")
        if compare:
            handle.execute("ATTACH DATABASE ? AS saved", (compare.as_uri() + "?mode=ro",))
        schema = "saved" if compare else "main"
        counters = {}
        for (name,) in handle.execute(
            f"SELECT name FROM {schema}.sqlite_schema WHERE type='table' AND name NOT LIKE 'sqlite_%' ORDER BY name"
        ):
            table = table_name(name)
            count = handle.execute(f"SELECT count(*) FROM main.{table}").fetchone()[0]
            if compare:
                original = handle.execute(f"SELECT count(*) FROM saved.{table}").fetchone()[0]
                changes = handle.execute(
                    f"SELECT EXISTS(SELECT * FROM main.{table} EXCEPT SELECT * FROM saved.{table}),"
                    f"EXISTS(SELECT * FROM saved.{table} EXCEPT SELECT * FROM main.{table})"
                ).fetchone()
                if changes != (0, 0) or count != original:
                    raise ValueError("原表内容核对失败")
            counters[name] = count
        return {"version": version, "rows": counters}


def global_differences(qq: Path, wechat: Path) -> dict:
    with closing(readonly(qq)) as a, closing(readonly(wechat)) as b:
        queries = {
            "availability": "SELECT persona_id,enabled FROM persona_availability",
            "engine_profiles": "SELECT persona_id,configuration FROM conversation_profiles",
        }
        result = {}
        for key, sql in queries.items():
            left, right = dict(a.execute(sql)), dict(b.execute(sql))
            if key == "engine_profiles":
                left = {k: json.loads(v) for k, v in left.items()}
                right = {k: json.loads(v) for k, v in right.items()}
            result[key] = sum(
                left.get(role) != right.get(role) for role in left.keys() | right.keys()
            )
        return result


async def prepare_copy(path: Path, channel: str):
    async with Store.open(path) as store:
        rows = await store._rows("SELECT count(*) FROM inbound_tasks WHERE channel<>?", (channel,))
        if rows[0][0]:
            raise ValueError("数据库含其他渠道任务")
        for sql in (*MODEL_METER_SCHEMA, *(QQ_RECOVERY if channel == "qq" else ())):
            await store._write(sql)


def backup_ilink(root: Path, output: Path) -> dict:
    # Read each 0600 file as a single inode. No credential, cursor, or identifier is printed.
    counts = {}
    for folder in ("ilink", "ilink-cursors"):
        source = root / folder
        if source.is_symlink() or not source.is_dir():
            raise ValueError("无效的微信绑定或游标目录")
        destination = private_dir(output / folder)
        files = [
            path
            for path in sorted(source.iterdir())
            if not path.name.startswith(".") and (folder != "ilink" or path.suffix == ".json")
        ]
        for path in files:
            with os.fdopen(os.open(path, os.O_RDONLY | os.O_NOFOLLOW), "rb") as source:
                mode = os.fstat(source.fileno()).st_mode
                if not stat.S_ISREG(mode) or mode & 0o077:
                    raise ValueError("微信状态须为私有普通文件")
                data = source.read()
            target = destination / path.name
            with os.fdopen(
                os.open(target, os.O_WRONLY | os.O_CREAT | os.O_EXCL, 0o600), "wb"
            ) as out:
                out.write(data)
                out.flush()
                os.fsync(out.fileno())
            if target.read_bytes() != data:
                raise ValueError("微信状态核对失败")
        counts[folder] = len(files)
    return counts


def rehearsal(qq: Path, wechat: Path, output: Path, ilink_state: Path | None = None):
    roots = {name: path.resolve(strict=True) for name, path in (("qq", qq), ("ilink", wechat))}
    output = output.resolve()
    if roots["qq"].samefile(roots["ilink"]) or any(
        output.is_relative_to(path.parent) for path in roots.values()
    ):
        raise ValueError("需要不同的两个源数据库与独立演练目录")
    output.mkdir(mode=0o700)
    results = {}
    snapshots = private_dir(output / "snapshots")
    for channel, source in roots.items():
        saved = snapshots / f"{channel}.sqlite3"
        candidate = private_dir(output / channel) / "bot.sqlite3"
        backup_database(source, saved)
        source_stats = check(saved)
        backup_database(saved, candidate)
        asyncio.run(prepare_copy(candidate, channel))
        atomic_write(candidate.parent / ".bigfatfish-v2", "core")
        verified = check(candidate, saved)
        rollback = private_dir(output / "rollback") / f"{channel}.sqlite3"
        backup_database(candidate, rollback)
        # The last release can open the current v11 data after a rollback.
        assert check(rollback, saved) == verified == source_stats
        results[channel] = verified
    differences = global_differences(snapshots / "qq.sqlite3", snapshots / "ilink.sqlite3")
    report = {
        "channels": results,
        "global_config_differences": differences,
        "integrity": "ok",
        "rollback_v11": "ok",
        "binding_backup": backup_ilink(ilink_state, private_dir(output / "adapter"))
        if ilink_state
        else None,
        "online_sqlite_consistency_only": True,
    }
    atomic_write(output / "report.json", json.dumps(report, ensure_ascii=False, indent=2))
    return report


def main():
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument("--qq", type=Path, required=True)
    parser.add_argument("--ilink", type=Path, required=True)
    parser.add_argument("--output", type=Path, required=True)
    parser.add_argument("--ilink-state", type=Path)
    args = parser.parse_args()
    os.umask(0o077)
    try:
        result = rehearsal(args.qq, args.ilink, args.output, args.ilink_state)
    except (OSError, ValueError, sqlite3.Error) as error:
        raise SystemExit(f"演练失败 · {type(error).__name__}") from None
    print(json.dumps(result, ensure_ascii=False))


if __name__ == "__main__":
    main()
