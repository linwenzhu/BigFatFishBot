"""Canonical writing material and controlled reconciliation of surviving source records."""

from collections import Counter, defaultdict
from dataclasses import dataclass
from math import isfinite
from typing import NamedTuple
from zoneinfo import ZoneInfo

from ..store import fingerprint


@dataclass(frozen=True)
class Source:
    key: str
    stamp: float
    side: str
    body: str
    version: int
    kind: str
    precision: str
    granularity: str
    delivery: str
    ordinal: int = 0


class MaterialRow(NamedTuple):
    source: str
    stamp: float
    side: str
    body: str
    version: int
    kind: str
    precision: str
    granularity: str
    delivery: str


# Qualifying realtime material and approved historical ranges are interpreted identically
# by the date preview and by the generation worker.
WINDOW = """
    FROM dw_material m LEFT JOIN dw_sources p ON p.source=m.source
    WHERE m.scope=? AND m.generation=? AND m.consent=? AND m.stamp>=? AND m.stamp<?
      AND m.expires>? AND (m.stamp>=? OR (m.history=1 AND EXISTS(
         SELECT 1 FROM dw_history h WHERE h.scope=m.scope AND h.consent=m.consent
           AND h.generation=m.generation AND h.profile_key=? AND m.stamp>=h.start AND m.stamp<h.end)))
"""
MATERIAL = (
    """SELECT m.source,m.stamp,m.side,m.body,m.version,
                coalesce(p.kind,'legacy_unknown'),coalesce(p.precision,'unknown'),
                coalesce(p.granularity,'unknown'),coalesce(p.delivery,'uncertain')
"""
    + WINDOW
    + " ORDER BY m.stamp,coalesce(p.ordinal,0),m.source LIMIT 1001"
)


def window_params(scope, generation, consent, start, cutoff, now, since, profile):
    return scope, generation, consent, start, cutoff, now, since, profile


async def read_window(store, scope, generation, consent, start, cutoff, now, since, profile):
    rows = await store._rows(
        MATERIAL, window_params(scope, generation, consent, start, cutoff, now, since, profile)
    )
    return [MaterialRow(*entry) for entry in rows]


def subscription(db, scope):
    return db.execute(
        """SELECT s.channel,s.account,s.peer,s.persona,s.endpoint,s.profile_key,s.since,s.model_since,
                  s.revision,s.timezone,s.model_policy,s.retention_hours,s.extended_since,
                  coalesce((SELECT revision FROM data_generation WHERE user_id=s.scope),'')
           FROM dw_subscriptions s JOIN users u ON u.id=s.scope
           JOIN persona_grants g ON g.user_id=s.scope AND g.persona_id=s.persona
           JOIN model_consent mc ON mc.user_id=s.scope AND mc.scope=s.endpoint
           WHERE s.scope=? AND u.state='allowed' AND u.consent=1 AND s.model_since IS NOT NULL
           AND s.model_policy=4 AND s.persona='shen_jianwei'""",
        (scope,),
    ).fetchone()


def sources(db, scope, channel, generation, quality_allowed, now):
    tasks = db.execute(
        """SELECT t.id,t.message_key,t.created,t.updated,t.batch_id,t.payload,
                  coalesce(a.persona_id,t.persona_id),
                  CASE WHEN json_valid(c.proposal) THEN json_extract(c.proposal,'$.version') END,
                  capture.version
           FROM inbound_tasks t LEFT JOIN inbound_tasks a ON a.id=t.batch_id
                AND a.user_scope=t.user_scope AND a.channel=t.channel AND a.generation=t.generation
           LEFT JOIN task_commits c ON c.task_id=coalesce(a.id,t.id)
           LEFT JOIN dw_captures capture ON capture.anchor=coalesce(t.batch_id,t.id)
                AND capture.scope=t.user_scope AND capture.generation=t.generation
           WHERE t.user_scope=? AND t.channel=? AND t.generation=?
             AND t.phase NOT IN ('cancelled','received')""",
        (scope, channel, generation),
    ).fetchall()
    events = db.execute(
        """SELECT e.id,e.origin_hash,e.created,e.persona_version,t.id,t.question,t.answer
           FROM conversation_events e LEFT JOIN turns t ON t.event_id=e.id
                AND t.user_id=e.user_id AND t.persona_id=e.persona_id
                AND t.persona_version=e.persona_version
           WHERE e.user_id=? AND e.persona_id='shen_jianwei'""",
        (scope,),
    ).fetchall()
    by_origin = {origin: event for event in events if (origin := event[1])}
    by_batch = {}
    incoming = defaultdict(list)
    provider_versions = {}
    for key, message, created, updated, batch, payload, role, proposal, capture in tasks:
        anchor = batch or key
        event = by_origin.get(fingerprint(message))
        if event:
            by_batch[anchor] = event
        if role == "shen_jianwei" and (capture or proposal):
            provider_versions[anchor] = capture or proposal
        incoming[anchor].append((key, created, updated, payload, role, event))
    known_parts = defaultdict(list)
    for anchor, key, position, body, outcome in db.execute(
        """SELECT p.task_id,p.id,p.position,p.body,p.outcome FROM outbound_parts p
           JOIN inbound_tasks t ON t.id=p.task_id
           WHERE t.user_scope=? AND t.channel=? AND t.generation=? ORDER BY p.position,p.id""",
        (scope, channel, generation),
    ):
        known_parts[anchor].append((key, position, body, outcome))

    result, duplicate_proofs = [], {}
    linked = {}
    for anchor, batch in incoming.items():
        event = by_batch.get(anchor)
        version = provider_versions.get(anchor) or (event[3] if event else 0)
        for key, created, _, payload, role, direct in batch:
            if role == "shen_jianwei" or (role is None and direct):
                result.append(
                    Source(
                        "u:" + key,
                        created,
                        "user",
                        payload,
                        version,
                        "inbound",
                        "message_created",
                        "message",
                        "received",
                    )
                )
        anchor_time = next((updated for key, _, updated, _, _, _ in batch if key == anchor), None)
        for key, position, body, outcome in known_parts[anchor]:
            if outcome == "accepted":
                result.append(
                    Source(
                        "v:" + key,
                        anchor_time,
                        "assistant",
                        body,
                        version,
                        "outbound",
                        "task_updated",
                        "part",
                        "accepted",
                        position,
                    )
                )
        if event:
            linked[event[0]] = (anchor, batch)

    for event, _, stamp, version, turn, question, answer in events:
        if turn is None:
            continue
        association = linked.get(event)
        parts = known_parts[association[0]] if association else []
        batch = association[1] if association else []
        if not batch or not all(item[3] for item in batch):
            result.append(
                Source(
                    f"hist:{turn}:u",
                    stamp,
                    "user",
                    question,
                    version,
                    "turn",
                    "event",
                    "round",
                    "archive_only",
                )
            )
        else:
            exact = len(batch) == 1 and question == batch[0][3]
            if exact:
                duplicate_proofs[f"hist:{turn}:u"] = ("u:" + batch[0][0],)
        if not parts:
            result.append(
                Source(
                    f"hist:{turn}:a",
                    stamp,
                    "assistant",
                    answer,
                    version,
                    "turn",
                    "event",
                    "round",
                    "archive_only",
                )
            )
        elif all(body and outcome == "accepted" for _, _, body, outcome in parts):
            if answer in ("".join(p[2] for p in parts), "\n".join(p[2] for p in parts)):
                duplicate_proofs[f"hist:{turn}:a"] = tuple("v:" + p[0] for p in parts)

    if quality_allowed:
        for event, version, stamp, question, answer in db.execute(
            """SELECT q.event_id,q.persona_version,q.created,q.question,q.reply
               FROM quality_turns q JOIN quality_permission p ON p.user_id=q.user_id
               WHERE q.user_id=? AND q.persona_id='shen_jianwei'
               AND q.created>=?""",
            (scope, now - 30 * 86400),
        ):
            if event not in linked and not any(e[0] == event and e[4] for e in events):
                for side, body in (("user", question), ("assistant", answer)):
                    result.append(
                        Source(
                            f"qt:{event}:{side[0]}",
                            stamp,
                            side,
                            body,
                            version,
                            "quality",
                            "round",
                            "round",
                            "quality_only",
                        )
                    )
    return result, duplicate_proofs


def plan_reconciliation(db, scope, request, now):
    sub = subscription(db, scope)
    if not sub:
        return {"scope": scope, "skipped": "authorization_missing"}
    (
        channel,
        account,
        peer,
        _,
        endpoint,
        profile,
        since,
        model_since,
        consent,
        zone,
        _,
        retention,
        extended,
        generation,
    ) = sub
    if fingerprint(channel, account, peer)[:32] != scope:
        return {"scope": scope, "skipped": "binding_mismatch"}
    if request["channel"] not in (None, channel) or request["profile"] not in (None, profile):
        return {"scope": scope, "skipped": "binding_mismatch"}
    ZoneInfo(zone)
    windows = tuple(
        sorted(
            (begin, end)
            for begin, end in request["windows"]
            if isfinite(begin) and isfinite(end) and 0 < begin < end <= now
        )
    )
    if len(windows) != len(request["windows"]):
        return {"scope": scope, "skipped": "invalid_history_window"}
    permits = tuple(
        db.execute(
            """SELECT start,end FROM dw_history WHERE scope=? AND profile_key=? AND consent=? AND generation=?""",
            (scope, profile, consent, generation),
        )
    )
    existing = dict(
        db.execute(
            "SELECT source,expires FROM dw_material WHERE scope=? AND generation=? AND consent=?",
            (scope, generation, consent),
        )
    )
    candidates, proofs = sources(db, scope, channel, generation, request["quality"], now)
    items, skipped = [], Counter()

    for entry in sorted(candidates, key=lambda item: (item.stamp or 0, item.ordinal, item.key)):
        if not isinstance(entry.body, str) or not entry.body.strip():
            skipped["missing_body"] += 1
            continue
        if entry.body.lstrip().startswith("/"):
            skipped["command"] += 1
            continue
        if type(entry.version) is not int or not 0 < entry.version <= request["version"]:
            skipped["unknown_version"] += 1
            continue
        stamp = entry.stamp
        if not stamp or not 0 < stamp < now:
            skipped["unknown_time"] += 1
            continue
        limit = min(
            request["retention"], retention, retention if extended and stamp >= extended else 72
        )
        expires = stamp + limit * 3600
        if expires <= now:
            skipped["expired"] += 1
            continue
        if stamp < max(since, model_since) and not any(
            a <= stamp < b for a, b in (*permits, *windows)
        ):
            skipped["outside_history_permit"] += 1
            continue
        if entry.key in existing:
            skipped["existing"] += 1
            continue
        items.append((entry, expires))
    available = {entry.key for entry, _ in items} | {
        key for key, expires in existing.items() if expires > now
    }
    duplicates = tuple(
        sorted(
            key
            for key, covered in proofs.items()
            if key in existing and all(part in available for part in covered)
        )
    )
    return dict(
        scope=scope,
        request=request,
        signature=sub,
        channel=channel,
        zone=zone,
        role_version=request["version"],
        items=items,
        skipped=dict(skipped),
        existing=len(existing),
        windows=windows,
        permits=permits,
        duplicates=duplicates,
        applied=0,
        removed=0,
        generation=generation,
        consent=consent,
        profile=profile,
        endpoint=endpoint,
    )


def apply_reconciliation(db, plan, now):
    if "items" not in plan:
        return plan
    db.execute("BEGIN IMMEDIATE")
    try:
        current = plan_reconciliation(db, plan["scope"], plan["request"], now)
        if current != plan:
            db.rollback()
            return {**plan, "items": [], "skipped": "source_or_authorization_changed"}
        scope, generation, consent = plan["scope"], plan["generation"], plan["consent"]
        for start, end in plan["windows"]:
            db.execute(
                """INSERT OR IGNORE INTO dw_history VALUES(?,?,?,?,?,?,?)""",
                (scope, consent, generation, plan["profile"], start, end, now),
            )
        for item, expires in plan["items"]:
            inserted = db.execute(
                """INSERT OR IGNORE INTO dw_material(source,scope,generation,consent,version,stamp,side,body,expires,history)
                   VALUES(?,?,?,?,?,?,?,?,?,1)""",
                (
                    item.key,
                    scope,
                    generation,
                    consent,
                    item.version,
                    item.stamp,
                    item.side,
                    item.body,
                    expires,
                ),
            ).rowcount
            if inserted:
                db.execute(
                    "INSERT INTO dw_sources VALUES(?,?,?,?,?,?)",
                    (
                        item.key,
                        item.kind,
                        item.precision,
                        item.granularity,
                        item.delivery,
                        item.ordinal,
                    ),
                )
                plan["applied"] += inserted
        for key in plan["duplicates"]:
            plan["removed"] += db.execute(
                "DELETE FROM dw_material WHERE source=? AND scope=? AND consent=? AND generation=?",
                (key, scope, consent, generation),
            ).rowcount
        db.commit()
        return plan
    except BaseException:
        db.rollback()
        raise
