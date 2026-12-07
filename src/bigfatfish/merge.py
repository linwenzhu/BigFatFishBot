"""Merge consistent read-only backups in a new private output directory."""

import argparse
import asyncio
import json
import sqlite3
import time
from contextlib import closing
from datetime import datetime, timezone
from pathlib import Path
from uuid import NAMESPACE_OID, uuid5

from .daily_writing.schema import DAILY_TABLES
from .files import atomic_write, backup_database
from .store import Store

ORDER = (
    "users",
    "seen",
    "persona_availability",
    "persona_selection",
    "persona_grants",
    "data_generation",
    "conversation_events",
    "turns",
    "memory",
    "memory_items",
    "memory_sources",
    "turn_history_inputs",
    "turn_memory_inputs",
    "plot_evidence",
    "plot_chat_evidence",
    "plot_discoveries",
    "plot_beliefs",
    "archive_progress",
    "narrative_state",
    "archive_retry",
    "persona_state",
    "usage",
    "model_daily",
    "quality_permission",
    "quality_turns",
    "quality_feedback",
    "director_state",
    "director_sources",
    "tool_preferences",
    "tool_source_sets",
    "tool_dialogue",
    "tool_daily",
    "web_daily",
    "search_sessions",
    "network_daily",
)
SCOPE_TABLES = ("model_daily", "tool_daily", "web_daily", "network_daily")
USER_TABLES = set(ORDER) - {"users", "seen", "persona_availability", *SCOPE_TABLES}
CONFLICT = {
    "seen": "ON CONFLICT(fingerprint) DO UPDATE SET expires=max(expires,excluded.expires)",
    "persona_selection": "ON CONFLICT(user_id) DO UPDATE SET persona_id=CASE WHEN excluded.persona_id<>'default' THEN excluded.persona_id ELSE persona_selection.persona_id END",
    "persona_availability": "ON CONFLICT(persona_id) DO UPDATE SET enabled=min(enabled,excluded.enabled)",
    "data_generation": "ON CONFLICT(user_id) DO NOTHING",
    "quality_permission": "ON CONFLICT(user_id) DO UPDATE SET enabled_at=min(enabled_at,excluded.enabled_at)",
    "usage": "ON CONFLICT(user_id,model) DO UPDATE SET requests=requests+excluded.requests,input=input+excluded.input,output=output+excluded.output",
    "model_daily": "ON CONFLICT(day,scope) DO UPDATE SET requests=requests+excluded.requests,tokens=tokens+excluded.tokens,cost=cost+excluded.cost",
    "tool_preferences": "ON CONFLICT(user_id) DO UPDATE SET auto_web=min(auto_web,excluded.auto_web)",
    "tool_daily": "ON CONFLICT(day,scope,tool) DO UPDATE SET "
    "calls=calls+excluded.calls,failed=failed+excluded.failed,elapsed_ms=elapsed_ms+excluded.elapsed_ms,"
    "timeouts=timeouts+excluded.timeouts,denied=denied+excluded.denied,sources=sources+excluded.sources",
    "web_daily": "ON CONFLICT(day,scope) DO UPDATE SET used=used+excluded.used",
    "search_sessions": "ON CONFLICT(user_id,persona_id) DO UPDATE SET "
    "entity=excluded.entity,query=excluded.query,sources=excluded.sources,updated=excluded.updated,"
    "expires=excluded.expires WHERE excluded.updated>search_sessions.updated",
    "network_daily": "ON CONFLICT(day,scope,provider,operation) DO UPDATE SET "
    "attempts=attempts+excluded.attempts,succeeded=succeeded+excluded.succeeded,failed=failed+excluded.failed,"
    "unknown=unknown+excluded.unknown,cost=cost+excluded.cost,elapsed_ms=elapsed_ms+excluded.elapsed_ms,"
    "input_tokens=input_tokens+excluded.input_tokens,output_tokens=output_tokens+excluded.output_tokens",
}
for _table in (
    "persona_grants",
    "memory_sources",
    "turn_history_inputs",
    "turn_memory_inputs",
    "director_sources",
):
    CONFLICT[_table] = "ON CONFLICT DO NOTHING"


V2_OPERATION_TABLES = frozenset(
    {
        "inbound_tasks",
        "outbound_parts",
        "task_commits",
        "admin_audit",
        "conversation_profiles",
        "conversation_pilots",
        "quality_capture",
        "quality_review",
        "quality_candidate",
        "model_consent",
        "d13_model_meter",
        "d14_model_labels",
        "d15_model_usage",
        "d17_model_attempts",
        "d17_model_holds",
    }
)


def counts(connection):
    tables = [
        name
        for (name,) in connection.execute(
            "SELECT name FROM sqlite_schema WHERE type='table' AND name NOT LIKE 'sqlite_%'"
        )
    ]
    if set(tables) - set(ORDER) - V2_OPERATION_TABLES - DAILY_TABLES:
        raise ValueError("输入数据库含未知表")
    result = {
        table: connection.execute(f'SELECT count(*) FROM "{table}"').fetchone()[0]
        for table in tables
    }
    if any(result.get(name) for name in DAILY_TABLES):
        raise ValueError("旧人格合并工具不能合并每日创作数据或配置")
    if any(result.get(name) for name in V2_OPERATION_TABLES):
        raise ValueError("旧人格合并工具不能合并含有 V2 运行记录的数据库")
    return result


def read_only(path):
    return sqlite3.connect(path.resolve().as_uri() + "?mode=ro", uri=True)


def check(connection):
    if (
        tuple(connection.execute("PRAGMA integrity_check").fetchone()) != ("ok",)
        or connection.execute("PRAGMA foreign_key_check").fetchone()
    ):
        raise ValueError("数据库完整性或外键检查失败")


async def migrate_copy(path):
    async with Store.open(path):
        pass


def insert(db, table, row):
    columns = ",".join('"' + key.replace('"', '""') + '"' for key in row)
    placeholders = ",".join("?" for _ in row)
    db.execute(
        f"INSERT INTO {table} ({columns}) VALUES ({placeholders}) {CONFLICT.get(table, '')}",
        tuple(row.values()),
    )


def merge_rows(db, trial, *, legacy: bool, prices: tuple[int, int]):
    overlap = set()
    suppressed = set()
    priority = ("allowed", "pending", "blocked")
    for right in trial.execute("SELECT * FROM users"):
        row = dict(right)
        user = row["id"]
        left = db.execute("SELECT state,consent,notice FROM users WHERE id=?", (user,)).fetchone()
        if left is None:
            insert(db, "users", row)
            continue
        overlap.add(user)
        consent = min(left[1], row["consent"])
        state = max((left[0], row["state"]), key=priority.index)
        db.execute(
            "UPDATE users SET state=?,consent=?,notice=? WHERE id=?",
            (
                state,
                consent,
                min(left[2], row["notice"]),
                user,
            ),
        )
        if not consent:
            suppressed.add(user)

    if legacy:
        day = datetime.fromtimestamp(time.time() + 8 * 3600, timezone.utc).date().isoformat()
        global_row = {"day": day, "scope": "global", "requests": 0, "tokens": 0, "cost": 0}
        for user, requests, prompt, completion in db.execute(
            "SELECT user_id,sum(requests),sum(input),sum(output) FROM usage GROUP BY user_id"
        ):
            cost = (prompt * prices[0] + completion * prices[1] + 999_999) // 1_000_000
            insert(
                db,
                "model_daily",
                {
                    "day": day,
                    "scope": f"user:{user}",
                    "requests": requests,
                    "tokens": prompt + completion,
                    "cost": cost,
                },
            )
            global_row["requests"] += requests
            global_row["tokens"] += prompt + completion
            global_row["cost"] += cost
        if global_row["requests"]:
            insert(db, "model_daily", global_row)

    # Do not revive an opted-out user's chat or feedback when either copy withdrew.
    for user in suppressed:
        for table in USER_TABLES:
            cols = {column[1] for column in db.execute(f"PRAGMA table_info({table})")}
            if "user_id" in cols:
                db.execute(f"DELETE FROM {table} WHERE user_id=?", (user,))
        for table in SCOPE_TABLES:
            db.execute(f"DELETE FROM {table} WHERE scope=?", (f"user:{user}",))

    offset = db.execute("SELECT coalesce(max(turn_id),0) FROM conversation_events").fetchone()[0]
    memory_offset = db.execute("SELECT coalesce(max(id),0) FROM memory_items").fetchone()[0]
    event_ids = {}
    memory_ids = {}
    quality_ids = {}
    for table in ORDER[1:]:
        for src in trial.execute(f"SELECT * FROM {table}"):
            row = dict(src)
            if row.get("user_id") in suppressed or (
                table in SCOPE_TABLES and row["scope"].removeprefix("user:") in suppressed
            ):
                continue
            if table == "conversation_events":
                old = row["id"]
                if (
                    row["origin_hash"]
                    and db.execute(
                        "SELECT 1 FROM conversation_events WHERE user_id=? AND persona_id=? AND origin_hash=?",
                        (row["user_id"], row["persona_id"], row["origin_hash"]),
                    ).fetchone()
                ):
                    raise ValueError("两份数据含同源消息，需审查后合并")
                if db.execute("SELECT 1 FROM conversation_events WHERE id=?", (old,)).fetchone():
                    row["id"] = uuid5(NAMESPACE_OID, f"vera-trial-event:{old}").hex
                event_ids[old] = row["id"]
                if row["turn_id"] is not None:
                    row["turn_id"] += offset
            elif table == "quality_turns":
                old = row["event_id"]
                candidate = event_ids.get(old, old)
                if db.execute(
                    "SELECT 1 FROM quality_turns WHERE event_id=?", (candidate,)
                ).fetchone():
                    candidate = uuid5(NAMESPACE_OID, f"vera-trial-quality:{old}").hex
                row["event_id"] = quality_ids[old] = candidate
            elif table == "quality_feedback":
                if row["event_id"] not in quality_ids:
                    continue
                row["event_id"] = quality_ids[row["event_id"]]
            elif "event_id" in row:
                if row["event_id"] not in event_ids:
                    continue
                row["event_id"] = event_ids[row["event_id"]]
                if "prior_id" in row:
                    if row["prior_id"] not in event_ids:
                        continue
                    row["prior_id"] = event_ids[row["prior_id"]]

            if table == "turns":
                row["id"] += offset
            if table in {"narrative_state", "archive_retry"}:
                for name in ("last_turn", "evidence_turn"):
                    if row.get(name):
                        row[name] += offset
            if table == "memory_items":
                old = row["id"]
                row["id"] += memory_offset
                if row["supersedes_id"] is not None:
                    row["supersedes_id"] += memory_offset
                refs = json.loads(row["sources"])
                row["sources"] = json.dumps(
                    [event_ids.get(ref, ref) if isinstance(ref, str) else ref for ref in refs],
                    ensure_ascii=False,
                )
                existing = db.execute(
                    "SELECT id FROM memory_items WHERE user_id=? AND persona_id=? AND kind=? AND digest=?",
                    (row["user_id"], row["persona_id"], row["kind"], row["digest"]),
                ).fetchone()
                memory_ids[old] = existing[0] if existing else row["id"]
                if existing:
                    continue
            if "memory_id" in row:
                if row["memory_id"] not in memory_ids:
                    continue
                row["memory_id"] = memory_ids[row["memory_id"]]
            insert(db, table, row)
    return {"overlap": len(overlap), "withheld_for_consent": len(suppressed)}


def rehearsal(original: Path, vera: Path, output: Path, prices: tuple[int, int] = (0, 0)):
    original, vera = original.resolve(strict=True), vera.resolve(strict=True)
    if original == vera or not original.is_file() or not vera.is_file():
        raise ValueError("需要两份不同的 SQLite 数据库")
    raw_output = output.absolute()
    output = raw_output.resolve()
    if any(output == p or output.is_relative_to(p.parent) for p in (original, vera)):
        raise ValueError("请在独立目录运行演练")
    # Refuse any existing directory. A prior result remains reproducible and untouched.
    output.mkdir(mode=0o700)
    copies = (output / "original.snapshot.sqlite3", output / "vera.snapshot.sqlite3")
    targets = (output / "bot.sqlite3", output / "vera.staging.sqlite3")
    report = {"sources": []}
    for source, snapshot, target in zip((original, vera), copies, targets, strict=True):
        backup_database(source, snapshot)
        with closing(read_only(snapshot)) as db:
            check(db)
            report["sources"].append(
                {"version": db.execute("PRAGMA user_version").fetchone()[0], "tables": counts(db)}
            )
        backup_database(snapshot, target)
        asyncio.run(migrate_copy(target))
    with closing(sqlite3.connect(targets[0])) as db, closing(read_only(targets[1])) as trial:
        db.row_factory = trial.row_factory = sqlite3.Row
        db.execute("PRAGMA foreign_keys=ON")
        db.execute("BEGIN IMMEDIATE")
        try:
            report["reconciliation"] = merge_rows(
                db, trial, legacy="model_daily" not in report["sources"][0]["tables"], prices=prices
            )
            check(db)
            report["candidate"] = {
                "version": db.execute("PRAGMA user_version").fetchone()[0],
                "tables": counts(db),
            }
            db.commit()
        except BaseException:
            db.rollback()
            raise
        db.execute("PRAGMA wal_checkpoint(TRUNCATE)")
    report["integrity"] = "ok"
    report["foreign_keys"] = "ok"
    atomic_write(output / "report.json", json.dumps(report, ensure_ascii=False, indent=2) + "\n")
    return report


def main():
    parser = argparse.ArgumentParser()
    parser.add_argument("original", type=Path)
    parser.add_argument("vera", type=Path)
    parser.add_argument("output", type=Path)
    parser.add_argument("--prices", nargs=2, type=int, default=(0, 0), metavar=("INPUT", "OUTPUT"))
    args = parser.parse_args()
    try:
        if min(args.prices) < 0:
            raise ValueError("价格不能为负数")
        report = rehearsal(args.original, args.vera, args.output, tuple(args.prices))
    except (OSError, ValueError, sqlite3.Error) as error:
        # SQL errors can contain private unique values. Keep the emitted reason structural.
        raise SystemExit(f"合并未完成，保留输入和独立演练目录 · {type(error).__name__}") from None
    print(json.dumps(report, ensure_ascii=False, indent=2))


if __name__ == "__main__":
    main()
