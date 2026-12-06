#!/usr/bin/env python3
"""Isolated W1 entry point for dry-run, Fake and explicitly approved synthetic pilot."""

import argparse
import asyncio
import hashlib
import json
import secrets
import sqlite3
import sys
from pathlib import Path

import httpx

from bigfatfish.daily_writing.context import MAX_INPUT, canonical, prepare
from bigfatfish.daily_writing.contracts import Rejected
from bigfatfish.daily_writing.experiment import GROUPS, PILOT, blind_pack, fixtures
from bigfatfish.daily_writing.paid import AttemptGate, build_paid_model, require_approval
from bigfatfish.daily_writing.writer import VISIBLE_TOKENS, FakeModel, Ledger, write_once
from bigfatfish.files import atomic_write, private_dir, read_private
from bigfatfish.providers.kimi import STANDARD_RATES

DEFAULT_CASES = Path(__file__).resolve().parents[1] / "tests/fixtures/vera_daily_writer/cases.json"
# This exact reviewed fixture is the only data the paid CLI can load.
PILOT_FIXTURE_SHA = "d813073f284f98d5f1b875e52bc149c4344d2d771592ce373b3a0e082f6df559"


def arguments():
    parser = argparse.ArgumentParser(description=__doc__)
    mode = parser.add_mutually_exclusive_group()
    mode.add_argument("--dry-run", action="store_true")
    mode.add_argument("--paid", action="store_true")
    parser.add_argument("--input", type=Path)
    parser.add_argument("--out", type=Path)
    parser.add_argument("--env-file", type=Path)
    parser.add_argument("--profile-id")
    parser.add_argument("--model-id")
    parser.add_argument("--approve-paid", action="store_true")
    parser.add_argument("--approve-synthetic-egress", action="store_true")
    parser.add_argument("--budget-micros", type=int)
    parser.add_argument("--blind-seed-file", type=Path)
    return parser.parse_args()


def prepare_cases(args):
    if args.paid:
        require_approval(
            approved=args.approve_paid,
            synthetic_egress=args.approve_synthetic_egress,
            budget=args.budget_micros,
            profile=args.profile_id,
            model_id=args.model_id,
        )
        if args.input is not None or args.env_file is None or args.out is None:
            raise Rejected("paid_pilot_requires_fixed_fixture_and_explicit_paths")
    with (args.input or DEFAULT_CASES).open("rb") as handle:
        raw = handle.read(2_000_001)
    if len(raw) > 2_000_000 or (args.paid and hashlib.sha256(raw).hexdigest() != PILOT_FIXTURE_SHA):
        raise Rejected("fixture_size_or_pilot_hash")
    rows = fixtures(raw)
    if args.paid:
        rows = tuple(row for row in rows if row.case_id in {f"syn-{case}" for case in PILOT})
        if len(rows) != len(PILOT):
            raise Rejected("pilot_case_set")
    prepared = []
    for case in rows:
        groups = [prepare(case, group) for group in GROUPS]
        if all(item.skip is None for item in groups):
            if len({item.messages[1]["content"] for item in groups}) != 1:
                raise Rejected("unequal_group_material")
        prepared.extend((case.case_id, item) for item in groups)
    return prepared


def diagnostics(prepared):
    return [
        dict(
            case_id=case,
            article_id=item.article_id,
            group=item.group,
            prompt_hash=item.prompt_hash,
            input_bound=item.input_bound,
            counts=item.counts,
            skip=item.skip,
        )
        for case, item in prepared
    ]


async def generate(args, prepared):
    if args.out is None:
        raise Rejected("missing_output_dir")
    if args.paid and any(item.skip for _, item in prepared):
        raise Rejected("paid_pilot_skipped_input")
    if args.paid:
        cap = args.budget_micros
        if cap > len(prepared) * STANDARD_RATES.cost(MAX_INPUT, 2_568):
            raise Rejected("budget_above_pilot_limit")
        if sum(STANDARD_RATES.cost(item.input_bound, 2_568) for _, item in prepared) > cap:
            raise Rejected("batch_budget_insufficient")
    else:
        cap = 0
    out = private_dir(args.out)
    state = private_dir(Path.home() / ".bigfatfish-w1-pilot") if args.paid else out
    ledger_path = state / "w1-attempts.sqlite3"
    if ledger_path.is_symlink():
        raise Rejected("unsafe_ledger_path")
    ledger_path.touch(mode=0o600, exist_ok=True)
    read_private(ledger_path, limit=0)
    ledger = Ledger(ledger_path, cap, paid=args.paid)
    gate = AttemptGate()
    transport = httpx.AsyncHTTPTransport(retries=0, trust_env=False) if args.paid else None
    hooks = {"request": [gate.verify]} if args.paid else {}
    reports = []
    async with httpx.AsyncClient(
        transport=transport,
        event_hooks=hooks,
        follow_redirects=False,
        trust_env=False,
    ) as http:
        model = build_paid_model(args.env_file, http) if args.paid else FakeModel()
        notes = diagnostics(prepared)
        for (_, item), note in zip(prepared, notes, strict=True):
            gate.reset()
            result = await write_once(
                item,
                model,
                ledger,
                rates=model.rates if args.paid else None,
                output_bound=model.output_bound(VISIBLE_TOKENS) if args.paid else VISIBLE_TOKENS,
            )
            record = (
                note
                | result.report()
                | dict(
                    model_id=model.name,
                    params=model.quality_options(VISIBLE_TOKENS, {}) if args.paid else {},
                    http_attempts=gate.attempts,
                )
            )
            reports.append(record)
            atomic_write(out / "runs.json", canonical(reports) + "\n")
            if args.paid and (result.reason or gate.attempts != 1):
                raise Rejected("paid_pilot_stopped")
    secrets_dir = private_dir(out / "review-key")
    seed_file = args.blind_seed_file or (secrets_dir / "seed.hex")
    if args.blind_seed_file is None and not seed_file.exists():
        atomic_write(seed_file, secrets.token_hex(32) + "\n")
    seed = bytes.fromhex(read_private(seed_file, limit=130).strip())
    pack, key = blind_pack(reports, seed)
    # Preserve the exact material provided to the reviewers, without identifiers, settings or groups.
    labels = {key[item["id"]]["case_id"]: item["case"] for item in pack}
    cards = {}
    for case, item in prepared:
        if item.group == "A" and not item.skip:
            packet = json.loads(item.messages[1]["content"].split("\n", 2)[1])
            cards[labels[case]] = packet
    atomic_write(out / "review-blind.json", canonical({"materials": cards, "entries": pack}) + "\n")
    atomic_write(secrets_dir / "unblind.json", canonical(key) + "\n")
    return reports


def main():
    args = arguments()
    try:
        prepared = prepare_cases(args)
        if args.dry_run:
            report = diagnostics(prepared)
        else:
            report = asyncio.run(generate(args, prepared))
        print(
            canonical(
                {
                    "mode": "dry" if args.dry_run else "paid" if args.paid else "fake",
                    "items": len(report),
                    "attempts": sum(row.get("attempt", 0) for row in report),
                }
            )
        )
        if args.dry_run:
            print(canonical(report))
        return 0
    except Rejected as exc:
        print(str(exc), file=sys.stderr)
    except (OSError, ValueError, sqlite3.Error):
        print("invalid_w1_input_or_local_state", file=sys.stderr)
    return 2


if __name__ == "__main__":
    raise SystemExit(main())
