#!/usr/bin/env python3
"""Explicit, read-only, one-shot friend1 A/D literary comparison."""

import argparse
import asyncio
import json
import re
import secrets
import sqlite3
import sys
from collections import Counter
from contextlib import closing
from datetime import datetime, timedelta
from pathlib import Path
from zoneinfo import ZoneInfo

import httpx
from dotenv import dotenv_values

from bigfatfish.budget import model_input_bound
from bigfatfish.daily_writing.context import MAX_INPUT, Prepared, canonical
from bigfatfish.daily_writing.contracts import CREDENTIAL, Rejected, clean
from bigfatfish.daily_writing.skill import digest, instructions
from bigfatfish.daily_writing.writer import VISIBLE_TOKENS, Ledger, write_once
from bigfatfish.files import atomic_write, private_dir, read_private
from bigfatfish.model import ModelRates
from bigfatfish.persona.plot import Plot
from bigfatfish.persona.registry import load_persona
from bigfatfish.providers.kimi import Kimi, kimi_consent_scope
from bigfatfish.settings import KIMI_STANDARD, Settings
from bigfatfish.store import fingerprint

ENDPOINT = "https://api.moonshot.cn/v1"
ROLE_ID = "shen_jianwei"
TZ = ZoneInfo("Asia/Shanghai")
DAY = datetime(2026, 12, 6, tzinfo=TZ)
OUTPUT = VISIBLE_TOKENS + 768
BUDGET = 1_000_000  # micro-CNY, for API usage only
RATES = ModelRates(13_000_000, 68_000_000, 1_300_000, 13_000_000)
IDENTIFIER = re.compile(
    r"https?://[^\s）)】]+|[\w.+-]+@[\w.-]+\.[A-Za-z]{2,}|(?<!\d)(?:\+?86[- ]?)?1[3-9]\d{9}(?!\d)"
    r"|(?<!\w)\d{15,18}[xX]?(?!\w)"
)
VISIBLE = {
    "identity": ("name", "occupation", "gender", "invariants"),
    "personality": ("traits", "motivation", "conflict", "surface", "inner"),
    "values": ("top_values", "friendship", "trust"),
    "language": ("voice_summary", "word_choices", "humor", "self_pronoun"),
    "social": ("address_user", "initial_distance", "care", "teasing"),
    "world": ("present",),
}


def data_paths(state: Path):
    service = json.loads(read_private(state / "services.json"))
    deployment = json.loads(read_private(Path(service["dual_config"])))
    binding = json.loads(read_private(Path(service["ilink_state_root"]) / "ilink" / "friend1.json"))
    if not binding["user_id"] or not binding["bot_id"]:
        raise Rejected("binding_missing")
    return (
        Path(deployment["ilink"]) / "bot.sqlite3",
        fingerprint("ilink", binding["bot_id"], binding["user_id"])[:32],
        (binding["user_id"], binding["bot_id"]),
        deployment["ilink_policy"]["plot_dir"],
    )


def readonly(path: Path):
    db = sqlite3.connect(path.resolve().as_uri() + "?mode=ro", uri=True, timeout=2)
    db.execute("PRAGMA query_only=ON")
    return db


def consent(db, scope):
    row = db.execute(
        """SELECT u.state, u.consent, p.persona_id, g.revision,
                  EXISTS(SELECT 1 FROM model_consent AS m WHERE m.user_id=u.id AND m.scope=?)
           FROM users AS u LEFT JOIN persona_selection AS p ON p.user_id=u.id
           LEFT JOIN data_generation AS g ON g.user_id=u.id WHERE u.id=?""",
        (kimi_consent_scope(ENDPOINT), scope),
    ).fetchone()
    if not row or row[:3] != ("allowed", 1, ROLE_ID) or row[4] != 1:
        raise Rejected("production_consent_or_scope_changed")
    return row[3]


def redactor(identifiers, vault):
    def project(value):
        value = clean(value).strip()
        if CREDENTIAL.search(value):
            return ""
        for identifier in identifiers:
            value = value.replace(identifier, "[标识已隐去]")
        return vault.redact(IDENTIFIER.sub("[标识已隐去]", value))

    return project


def authorized_turns(db, scope, end):
    query = """
        SELECT t.id,t.question,t.answer,e.persona_version,e.created,e.origin_hash
        FROM turns AS t JOIN conversation_events AS e
          ON e.id=t.event_id AND e.user_id=t.user_id AND e.persona_id=t.persona_id
        WHERE t.user_id=? AND t.persona_id=? AND e.created>=? AND e.created<?
        ORDER BY e.created,t.id
    """
    rows = db.execute(query, (scope, ROLE_ID, DAY.timestamp(), end.timestamp())).fetchall()
    records = db.execute(
        """SELECT t.message_key,t.created,
                  EXISTS(SELECT 1 FROM task_commits AS c WHERE c.task_id=t.id AND c.committed=1),
                  EXISTS(SELECT 1 FROM outbound_parts AS o WHERE o.task_id=t.id AND o.outcome='accepted')
           FROM inbound_tasks AS t WHERE t.user_scope=? AND t.channel='ilink' AND t.persona_id=?
           AND t.created>=? AND t.created<?""",
        (scope, ROLE_ID, DAY.timestamp(), end.timestamp()),
    )
    return rows, {
        fingerprint(key): (when, committed and received)
        for key, when, committed, received in records
    }


def capture(state: Path, cutoff=None):
    db_path, scope, identifiers, plot_dir = data_paths(state)
    values = dotenv_values(verbose=False, dotenv_path=state / "core.env", interpolate=False)
    role_dir = Path(values["PERSONA_DIR"])
    persona_bytes = (role_dir / f"{ROLE_ID}.json").read_bytes()
    role = load_persona(persona_bytes, "VERA")
    if role.id != ROLE_ID or not role.finite_view:
        raise Rejected("role_identity")
    vault = Plot(None, Path(plot_dir), role_dir).load(role)
    project = redactor((*identifiers, scope), vault)
    ceiling = min(datetime.now(TZ), DAY + timedelta(days=1))
    end = cutoff or ceiling
    if not DAY < end <= ceiling:
        raise Rejected("snapshot_before_day")
    summary = Counter()
    with closing(readonly(db_path)) as db, db:
        db.execute("BEGIN")
        revision = consent(db, scope)
        rows, receipts = authorized_turns(db, scope, end)
        events = db.execute(
            "SELECT count(*) FROM conversation_events WHERE user_id=? AND persona_id=? "
            "AND created>=? AND created<?",
            (scope, ROLE_ID, DAY.timestamp(), end.timestamp()),
        ).fetchone()[0]
    summary["events_without_retained_turn"] = max(0, events - len(rows))
    materials = []
    for _, question, answer, version, stamp, origin in rows:
        if origin not in receipts or not receipts[origin][1]:
            summary["unverified_turns"] += 1
            continue
        if question.lstrip().startswith("/"):
            summary["command_turns"] += 1
            continue
        user, vera = project(question), project(answer)
        if not user or not vera:
            summary["sensitive_or_empty_turns"] += 1
            continue
        arrived = datetime.fromtimestamp(receipts[origin][0], TZ).isoformat()
        settled = datetime.fromtimestamp(stamp, TZ).isoformat()
        n = len(materials) // 2 + 1
        materials.extend(
            (
                dict(source_id=f"u-{n}", time=arrived, speaker="user", text=user),
                dict(source_id=f"v-{n}", time=settled, speaker="assistant", text=vera),
            )
        )
        summary[f"accepted_v{version}"] += 1
    if not materials:
        raise Rejected("no_verified_received_delivered_pairs")
    person = {"source_id": "role", "name": role.name, "version": role.version}
    for category, names in VISIBLE.items():
        fields = role.profile.get(category, {})
        person[category] = [
            (fact.label, projected)
            for key in names
            if (fact := fields.get(key)) and (projected := project(fact.text))
        ]
    for name, text in (
        ("spoken_voice", role.voice),
        ("fiction_boundary", role.roleplay.relationship if role.roleplay else ""),
    ):
        person[name] = project(text)
    packet = dict(
        target_date=DAY.date().isoformat(),
        timezone=TZ.key,
        character_visible_profile=person,
        day_chat=materials,
    )
    metadata = {
        "from": DAY.isoformat(),
        "to_exclusive": end.isoformat(),
        "first_message": materials[0]["time"],
        "last_message": max(m["time"] for m in materials),
        "persona_version": role.version,
        "messages": len(materials),
        "exclusions_and_versions": dict(summary),
    }
    return packet, metadata, (db_path, scope, identifiers, revision, vault, digest(persona_bytes))


def plans(packet, private=None):
    material = canonical(packet).replace("<", r"\u003c").replace(">", r"\u003e")
    snapshot_hash = digest(canonical(packet).encode())
    role = packet["character_visible_profile"]
    ids = frozenset([role["source_id"], *(m["source_id"] for m in packet["day_chat"])])
    scope_ids = frozenset((*private[2], private[1])) if private else frozenset()
    for group in ("A", "D"):
        messages = [
            {"role": "system", "content": instructions(group)},
            {"role": "user", "content": f"<w1-material>\n{material}\n</w1-material>"},
        ]
        bound = model_input_bound(messages, {})
        if bound > MAX_INPUT:
            raise Rejected("context_over_budget")
        ident = digest(canonical(["w1-r1-friend1", snapshot_hash, group]).encode())
        yield Prepared(
            ident,
            group,
            tuple(messages),
            digest(canonical(messages).encode()),
            bound,
            ids,
            scope_ids,
            {},
        )


class PairGate:
    def __init__(self):
        self.total = 0
        self.active = False

    async def verify(self, request):
        if (
            not self.active
            or self.total >= 2
            or request.method != "POST"
            or str(request.url) != ENDPOINT + "/chat/completions"
        ):
            raise Rejected("unexpected_http_attempt")
        payload = json.loads(request.content)
        if (
            payload.get("model") != KIMI_STANDARD
            or payload.get("max_tokens") != OUTPUT
            or payload.get("reasoning_effort") != "low"
            or payload.get("tools")
            or payload.get("response_format") != {"type": "json_object"}
            or set(payload)
            - {"model", "messages", "max_tokens", "reasoning_effort", "response_format"}
        ):
            raise Rejected("unexpected_wire_parameters")
        self.active = False
        self.total += 1


def snapshot_for_run(args):
    out = args.out.absolute()
    private_dir(out.parent)
    snapshot_path = out / "input-snapshot.json"
    manifest_path = out / "snapshot-metadata.json"
    exists = out.exists() or out.is_symlink()
    old = None
    if exists:
        private_dir(out)
        old = json.loads(read_private(manifest_path, limit=16_384))
    cutoff = datetime.fromisoformat(old["to_exclusive"]) if old else None
    packet, metadata, private = capture(args.state, cutoff)
    prepared = tuple(plans(packet, private))
    reservation = sum(RATES.cost(p.input_bound, OUTPUT) for p in prepared)
    if reservation > BUDGET:
        raise Rejected("budget_exceeded")
    snapshot = canonical(packet) + "\n"
    metadata.update(
        snapshot_sha256=digest(snapshot.encode()),
        role_sha256=private[5],
        generation_sha256=digest((private[3] or "").encode()),
        reserved_cny_micros=reservation,
        prompt_metadata=[
            {"group": p.group, "hash": p.prompt_hash, "estimated_input_bound": p.input_bound}
            for p in prepared
        ],
    )
    if exists:
        if metadata != old or read_private(snapshot_path, limit=2_000_000) != snapshot:
            raise Rejected("snapshot_changed_or_consent_revised")
    else:
        out.mkdir(mode=0o700, exist_ok=False)
        atomic_write(snapshot_path, snapshot)
        snapshot_path.chmod(0o400)
        atomic_write(manifest_path, canonical(metadata) + "\n")
        manifest_path.chmod(0o400)
    return out, prepared, metadata, private


async def execute(args):
    if not args.authorize_literary_egress or args.approve_cny_micros != BUDGET:
        raise Rejected("explicit_literary_consent_and_budget_required")
    read_private(args.state / "core.env", limit=0)
    out, prepared, metadata, private = snapshot_for_run(args)
    if args.prepare_only:
        print(
            canonical(
                {
                    "status": "private_snapshot_prepared",
                    "messages": metadata["messages"],
                    "request_attempts": 0,
                    "reserved_cny_micros": metadata["reserved_cny_micros"],
                }
            )
        )
        return
    db_path, scope, _, revision, vault, _ = private
    gate = PairGate()
    async with httpx.AsyncClient(
        follow_redirects=False,
        trust_env=False,
        event_hooks={"request": [gate.verify]},
    ) as http:
        settings = Settings(_env_file=args.state / "core.env")
        model = Kimi(settings, http=http)
        if (
            str(model.client.base_url).rstrip("/") != ENDPOINT
            or model.client.max_retries != 0
            or model.name != KIMI_STANDARD
            or model.allowed_ids != {KIMI_STANDARD}
            or not model.json_mode
            or model.quality_options(VISIBLE_TOKENS, {})
            != {"reasoning_effort": "low", "max_tokens": OUTPUT}
        ):
            raise Rejected("configured_model_mismatch")
        labels = ("X", "Y") if secrets.randbelow(2) == 0 else ("Y", "X")
        audit = private_dir(out / "audit")
        review = private_dir(out / "works")
        atomic_write(
            audit / "group-mapping.json", canonical(dict(zip(labels, ("A", "D"), strict=True)))
        )
        ledger_path = audit / "attempts.sqlite3"
        ledger_path.touch(mode=0o600, exist_ok=False)
        ledger = Ledger(ledger_path, BUDGET, paid=True)
        stats = []
        for p, label in zip(prepared, labels, strict=True):
            with closing(readonly(db_path)) as db:
                if consent(db, scope) != revision:
                    raise Rejected("production_generation_changed")
            gate.active = True
            result = await write_once(p, model, ledger, rates=RATES, output_bound=OUTPUT)
            entry = {k: v for k, v in result.report().items() if k != "article"}
            stats.append(
                entry
                | {"group": p.group, "hash": p.prompt_hash, "estimated_input_bound": p.input_bound}
            )
            atomic_write(
                audit / "run.json",
                canonical(
                    metadata
                    | {
                        "request_attempts": gate.total,
                        "params": model.quality_options(VISIBLE_TOKENS, {}),
                        "model": model.name,
                        "runs": stats,
                    }
                )
                + "\n",
            )
            if not result.article:
                raise Rejected("generation_stopped_check_private_audit")
            a = result.article
            if vault.protects(a.title + "\n" + a.genre + "\n" + a.body):
                raise Rejected("suspected_private_plot_in_output")
            atomic_write(review / f"{label}.md", f"# {a.title}\n\n体裁　{a.genre}\n\n{a.body}\n")
    print(canonical({"request_attempts": gate.total, "complete_works": 2, "metadata": metadata}))


def main():
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument("--state", type=Path, required=True)
    parser.add_argument("--out", type=Path, required=True)
    parser.add_argument("--prepare-only", action="store_true")
    parser.add_argument("--authorize-literary-egress", action="store_true")
    parser.add_argument("--approve-cny-micros", type=int)
    try:
        asyncio.run(execute(parser.parse_args()))
    except Rejected as exc:
        print(str(exc), file=sys.stderr)
        return 2
    except (OSError, ValueError, KeyError, sqlite3.Error):
        print("invalid_local_state_or_configuration", file=sys.stderr)
        return 2
    return 0


if __name__ == "__main__":
    raise SystemExit(main())
