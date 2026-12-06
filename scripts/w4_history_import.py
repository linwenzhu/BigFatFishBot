#!/usr/bin/env python3
"""Authorized, idempotent import of still-present chat history into dw_material.

Default is a read-only dry run.  ``--apply`` writes one transaction per
authoritative database.  Only scopes/channels listed in the private allowlist
are accepted; the tool never prints message bodies or raw account identifiers.
"""

from __future__ import annotations

import argparse
import hashlib
import json
import os
import sqlite3
import sys
import time
from datetime import datetime
from pathlib import Path

ROLE = "shen_jianwei"


def fingerprint(value: str) -> str:
    raw = value.encode()
    digest = hashlib.sha256()
    digest.update(len(raw).to_bytes(8))
    digest.update(raw)
    return digest.hexdigest()


def private(path: Path) -> None:
    if path.is_symlink() or not path.is_file():
        raise SystemExit(f"FATAL: not a regular private file: {path}")
    mode = path.stat().st_mode & 0o777
    if mode & 0o077:
        raise SystemExit(f"FATAL: private file permissions too broad: {path}")


def load_allowlist(path: Path) -> dict:
    private(path)
    data = json.loads(path.read_text())
    scopes = {}
    for item in data.get("scopes", []):
        if item.get("channel") not in {"qq", "ilink"} or not item.get("scope"):
            raise SystemExit("FATAL: invalid allowlist entry")
        scopes[(item["channel"], item["scope"])] = item
    if not scopes:
        raise SystemExit("FATAL: allowlist has no scopes")
    return scopes


def dual_roots(dual_path: Path) -> dict[str, Path]:
    private(dual_path)
    data = json.loads(dual_path.read_text())
    return {channel: Path(data[channel]) for channel in ("qq", "ilink")}


def connect(path: Path, *, readonly: bool = False) -> sqlite3.Connection:
    if path.is_symlink() or not path.is_file():
        raise SystemExit(f"FATAL: authoritative database missing: {path}")
    target = f"file:{path}?mode=ro" if readonly else str(path)
    connection = sqlite3.connect(target, timeout=30, isolation_level=None, uri=readonly)
    connection.execute("PRAGMA foreign_keys=ON")
    connection.execute("PRAGMA busy_timeout=30000")
    return connection


def subscription(connection, scope: str):
    return connection.execute(
        """SELECT channel,account,peer,persona,endpoint,profile_key,since,model_since,
                  revision,timezone,model_policy,retention_hours,manual_since
           FROM dw_subscriptions WHERE scope=?""",
        (scope,),
    ).fetchone()


def latest_version(connection, scope: str) -> int:
    return int(
        connection.execute(
            "SELECT max(persona_version) FROM turns WHERE user_id=? AND persona_id=?",
            (scope, ROLE),
        ).fetchone()[0]
        or 0
    )


def existing_material(connection, scope: str) -> int:
    return int(
        connection.execute("SELECT count(*) FROM dw_material WHERE scope=?", (scope,)).fetchone()[0]
    )


def plan_scope(
    connection,
    scope: str,
    *,
    now: float,
    retention_hours: int,
    role_version: int,
    quality_authorized: bool = False,
):
    sub = subscription(connection, scope)
    if not sub:
        return None
    (
        channel,
        account,
        peer,
        persona,
        endpoint,
        profile_key,
        since,
        model_since,
        revision,
        zone,
        policy,
        retention,
        manual,
    ) = sub
    user = connection.execute("SELECT state,consent FROM users WHERE id=?", (scope,)).fetchone()
    if not user or user[0] != "allowed" or not user[1]:
        return {"scope": scope, "skipped": "authorization_missing"}
    if persona != ROLE or policy != 4 or model_since is None:
        return {"scope": scope, "skipped": "writing_consent_missing"}
    generation = connection.execute(
        "SELECT coalesce(revision,'') FROM data_generation WHERE user_id=?", (scope,)
    ).fetchone()
    generation = generation[0] if generation else ""
    retention_hours = min(retention_hours, int(retention or 72))
    start = now - retention_hours * 3600
    surviving = {
        "inbound_bodies": int(
            connection.execute(
                "SELECT count(*) FROM inbound_tasks WHERE user_scope=? AND payload IS NOT NULL AND trim(payload)<>''",
                (scope,),
            ).fetchone()[0]
        ),
        "outbound_bodies": int(
            connection.execute(
                "SELECT count(*) FROM outbound_parts p JOIN inbound_tasks t ON t.id=p.task_id "
                "WHERE t.user_scope=? AND p.outcome='accepted' AND p.body IS NOT NULL AND trim(p.body)<>''",
                (scope,),
            ).fetchone()[0]
        ),
    }
    inbound = {}
    for task_id, key, created, payload in connection.execute(
        "SELECT id,message_key,created,payload FROM inbound_tasks WHERE user_scope=?",
        (scope,),
    ):
        if key:
            inbound[fingerprint(key)] = (task_id, created, payload is not None)

    parts_by_task = {}
    for task_id, part_id, body, proposal in connection.execute(
        """SELECT p.task_id,p.id,p.body,c.proposal FROM outbound_parts p
           JOIN task_commits c ON c.task_id=p.task_id
           JOIN inbound_tasks t ON t.id=p.task_id
           WHERE t.user_scope=? AND p.outcome='accepted' AND p.body IS NOT NULL
             AND trim(p.body)<>'' ORDER BY p.task_id,p.position""",
        (scope,),
    ):
        try:
            version = int(json.loads(proposal or "{}").get("version", 0))
        except (TypeError, ValueError):
            version = 0
        parts_by_task.setdefault(task_id, []).append((part_id, body, version))
    role_latest = max(role_version, latest_version(connection, scope))
    quality_rows = []
    quality_ok = bool(quality_authorized) and bool(
        connection.execute("SELECT 1 FROM quality_permission WHERE user_id=?", (scope,)).fetchone()
    )
    if quality_ok:
        quality_rows = connection.execute(
            """SELECT event_id,persona_version,created,question,reply FROM quality_turns
               WHERE user_id=? AND persona_id=? ORDER BY created""",
            (scope, ROLE),
        ).fetchall()
    rows = connection.execute(
        """SELECT t.id,t.question,t.answer,t.persona_version,e.created,e.origin_hash,e.id
           FROM turns t JOIN conversation_events e ON e.id=t.event_id
           WHERE t.user_id=? AND t.persona_id=? ORDER BY e.created,t.id""",
        (scope, ROLE),
    ).fetchall()
    turn_events = {row[6] for row in rows}
    items = []
    duplicates = []
    existing = existing_material(connection, scope)
    skipped = {"command": 0, "empty": 0, "version": 0, "expired": 0, "duplicate": 0, "no_time": 0}
    for turn_id, question, answer, version, created, origin, _event in rows:
        if version <= 0:
            skipped["version"] += 1
            continue
        match = inbound.get(origin) if origin else None
        q_stamp = match[1] if match else created
        q_precision = "inbound" if match else "event"
        for side, body, stamp, precision in (
            ("user", question, q_stamp, q_precision),
            ("assistant", answer, created, "event"),
        ):
            if not body or not body.strip():
                skipped["empty"] += 1
                continue
            if body.lstrip().startswith("/"):
                skipped["command"] += 1
                continue
            if not stamp or stamp < start or stamp >= now:
                skipped["expired"] += 1
                continue
            expires = stamp + retention_hours * 3600
            if expires <= now:
                skipped["expired"] += 1
                continue
            if side == "assistant" and match and parts_by_task.get(match[0]):
                for part_id, part_body, part_version in parts_by_task[match[0]]:
                    part_source = f"v:{part_id}"
                    if connection.execute(
                        "SELECT 1 FROM dw_material WHERE source=?", (part_source,)
                    ).fetchone():
                        skipped["duplicate"] += 1
                        continue
                    if part_version <= 0:
                        skipped["version"] += 1
                        continue
                    items.append(
                        {
                            "source": part_source,
                            "stamp": float(created),
                            "side": "assistant",
                            "body": part_body,
                            "version": part_version,
                            "expires": float(created + retention_hours * 3600),
                            "precision": "round",
                        }
                    )
                if connection.execute(
                    "SELECT 1 FROM dw_material WHERE source=?", (f"hist:{turn_id}:a",)
                ).fetchone() and (
                    parts_by_task.get(match[0])
                    or connection.execute(
                        """SELECT 1 FROM dw_material m JOIN outbound_parts p ON m.source='v:'||p.id
                           WHERE p.task_id=? AND p.outcome='accepted' LIMIT 1""",
                        (match[0],),
                    ).fetchone()
                ):
                    duplicates.append(f"hist:{turn_id}:a")
                continue
            if (
                side == "assistant"
                and match
                and connection.execute(
                    """SELECT 1 FROM dw_material m JOIN outbound_parts p ON m.source='v:'||p.id
                   WHERE p.task_id=? AND p.outcome='accepted' LIMIT 1""",
                    (match[0],),
                ).fetchone()
            ):
                # Accepted parts already represent this reply: never add the
                # merged round-level answer as a second canonical message.
                if connection.execute(
                    "SELECT 1 FROM dw_material WHERE source=?", (f"hist:{turn_id}:a",)
                ).fetchone():
                    duplicates.append(f"hist:{turn_id}:a")
                else:
                    skipped["duplicate"] += 1
                continue
            source = None
            if side == "user" and match:
                source = f"u:{match[0]}"
            elif side == "assistant" and match:
                found = connection.execute(
                    """SELECT p.id FROM outbound_parts p JOIN task_commits c ON c.task_id=p.task_id
                       WHERE p.task_id=? AND p.outcome='accepted' AND p.body=? LIMIT 1""",
                    (match[0], body),
                ).fetchone()
                if found:
                    source = f"v:{found[0]}"
            if (
                source
                and connection.execute(
                    "SELECT 1 FROM dw_material WHERE source=?", (source,)
                ).fetchone()
            ):
                skipped["duplicate"] += 1
                continue
            source = source or f"hist:{turn_id}:{side[0]}"
            if connection.execute("SELECT 1 FROM dw_material WHERE source=?", (source,)).fetchone():
                skipped["duplicate"] += 1
                continue
            items.append(
                {
                    "source": source,
                    "stamp": float(stamp),
                    "side": side,
                    "body": body,
                    "version": version,
                    "expires": float(expires),
                    "precision": precision,
                }
            )
    for event_id, version, created, question, reply in quality_rows:
        if event_id in turn_events:
            skipped["duplicate"] += 2
            continue
        for side, body in (("user", question), ("assistant", reply)):
            if not body or not body.strip():
                skipped["empty"] += 1
                continue
            if str(body).lstrip().startswith("/"):
                skipped["command"] += 1
                continue
            if not created or created < start or created >= now:
                skipped["expired"] += 1
                continue
            source = f"qt:{event_id}:{side[0]}"
            if connection.execute("SELECT 1 FROM dw_material WHERE source=?", (source,)).fetchone():
                skipped["duplicate"] += 1
                continue
            items.append(
                {
                    "source": source,
                    "stamp": float(created),
                    "side": side,
                    "body": body,
                    "version": int(version),
                    "expires": float(created + retention_hours * 3600),
                    "precision": "quality",
                }
            )
    return {
        "scope": scope,
        "channel": channel,
        "account_set": bool(account),
        "peer_set": bool(peer),
        "generation": generation,
        "consent": revision,
        "profile_key": profile_key,
        "start": start,
        "end": now,
        "existing": existing,
        "items": items,
        "duplicates": duplicates,
        "skipped": skipped,
        "role_version": role_latest,
        "retention_hours": retention_hours,
        "surviving": surviving,
        "quality_authorized": bool(quality_authorized),
        "quality_rows": len(quality_rows),
        "zone": zone,
    }


def day_key(stamp: float, zone: str) -> str:
    from zoneinfo import ZoneInfo

    return datetime.fromtimestamp(stamp, ZoneInfo(zone)).date().isoformat()


def apply_scope(connection, plan, now: float) -> None:
    scope = plan["scope"]
    connection.execute("BEGIN IMMEDIATE")
    try:
        # Re-validate in the write transaction: consent, role, generation and
        # provider fingerprint must all still match the plan.
        check = connection.execute(
            """SELECT s.channel,s.profile_key,s.revision,s.model_policy,u.state,u.consent,
                      coalesce((SELECT revision FROM data_generation WHERE user_id=s.scope),'')
               FROM dw_subscriptions s JOIN users u ON u.id=s.scope WHERE s.scope=?""",
            (scope,),
        ).fetchone()
        if not check:
            raise SystemExit("authorization changed before apply")
        channel, profile_key, revision, policy, state, consent, generation = check
        if (
            channel != plan["channel"]
            or profile_key != plan["profile_key"]
            or revision != plan["consent"]
            or generation != plan["generation"]
            or policy != 4
            or state != "allowed"
            or not consent
        ):
            raise SystemExit("authorization changed before apply")
        previous = connection.execute(
            """SELECT start,end FROM dw_history WHERE scope=? AND consent=? AND generation=?
               AND profile_key=? ORDER BY start LIMIT 1""",
            (scope, plan["consent"], plan["generation"], plan["profile_key"]),
        ).fetchone()
        if previous:
            connection.execute(
                """UPDATE dw_history SET start=?,end=? WHERE scope=? AND consent=?
                   AND generation=? AND profile_key=? AND start=?""",
                (
                    min(previous[0], plan["start"]),
                    max(previous[1], plan["end"]),
                    scope,
                    plan["consent"],
                    plan["generation"],
                    plan["profile_key"],
                    previous[0],
                ),
            )
            connection.execute(
                """DELETE FROM dw_history WHERE scope=? AND consent=? AND generation=?
                   AND profile_key=? AND start>?""",
                (scope, plan["consent"], plan["generation"], plan["profile_key"], previous[0]),
            )
        else:
            connection.execute(
                """INSERT INTO dw_history(scope,consent,generation,profile_key,start,end,created)
                   VALUES(?,?,?,?,?,?,?)""",
                (
                    scope,
                    plan["consent"],
                    plan["generation"],
                    plan["profile_key"],
                    plan["start"],
                    plan["end"],
                    now,
                ),
            )
        for source in plan.get("duplicates", []):
            connection.execute("DELETE FROM dw_material WHERE source=?", (source,))
        for item in plan["items"]:
            connection.execute(
                """INSERT OR IGNORE INTO dw_material(source,scope,generation,consent,version,
                   stamp,side,body,expires,history) VALUES(?,?,?,?,?,?,?,?,?,1)""",
                (
                    item["source"],
                    scope,
                    plan["generation"],
                    plan["consent"],
                    item["version"],
                    item["stamp"],
                    item["side"],
                    item["body"],
                    item["expires"],
                ),
            )
        connection.execute("COMMIT")
    except BaseException:
        connection.execute("ROLLBACK")
        raise


def report(plans, *, now: float, apply: bool) -> dict:
    result = {"apply": apply, "scopes": [], "totals": {}}
    totals = {"imported": 0, "existing": 0, "skipped": 0}
    for plan in plans:
        if plan is None:
            continue
        if "skipped" in plan and "items" not in plan:
            result["scopes"].append({"skipped": plan["skipped"]})
            continue
        by_day = {}
        for item in plan["items"]:
            day = day_key(item["stamp"], "Asia/Shanghai")
            slot = by_day.setdefault(day, {"user": 0, "assistant": 0})
            slot[item["side"]] += 1
        result["scopes"].append(
            {
                "channel": plan["channel"],
                "role_version": plan["role_version"],
                "retention_hours": plan["retention_hours"],
                "existing": plan["existing"],
                "surviving": plan["surviving"],
                "quality_authorized": plan.get("quality_authorized"),
                "quality_rows": plan.get("quality_rows"),
                "zone": plan["zone"],
                "importable": len(plan["items"]),
                "by_day": by_day,
                "skipped": plan["skipped"],
                "duplicates_removed": len(plan.get("duplicates", [])),
            }
        )
        totals["imported"] += len(plan["items"])
        totals["existing"] += plan["existing"]
        totals["skipped"] += sum(plan["skipped"].values())
        totals["duplicates_removed"] = totals.get("duplicates_removed", 0) + len(
            plan.get("duplicates", [])
        )
    result["totals"] = totals
    return result


def main(argv=None) -> int:
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument("--allowlist", type=Path, required=True)
    parser.add_argument("--dual-config", type=Path, required=True)
    parser.add_argument("--apply", action="store_true")
    parser.add_argument("--output", type=Path)
    args = parser.parse_args(argv)
    allow = load_allowlist(args.allowlist)
    roots = dual_roots(args.dual_config)
    now = time.time()
    plans = []
    connections = {}
    for (channel, scope), entry in allow.items():
        connection = connections.setdefault(
            channel, connect(roots[channel] / "bot.sqlite3", readonly=not args.apply)
        )
        plan = plan_scope(
            connection,
            scope,
            now=now,
            retention_hours=int(entry.get("retention_hours", 72)),
            role_version=int(entry.get("role_version", 0)),
            quality_authorized=bool(entry.get("quality_writing")),
        )
        if plan is None:
            print(f"WARN: allowlisted scope missing subscription ({channel})", file=sys.stderr)
            continue
        plans.append(plan)
        if args.apply and "items" in plan:
            apply_scope(connection, plan, now)
    for connection in connections.values():
        connection.close()
    data = report(plans, now=now, apply=args.apply)
    if args.output:
        args.output.write_text(json.dumps(data, ensure_ascii=False, indent=2))
        os.chmod(args.output, 0o600)
    print(json.dumps(data, ensure_ascii=False, indent=2))
    return 0


if __name__ == "__main__":
    raise SystemExit(main())
