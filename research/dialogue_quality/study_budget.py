"""Freeze the next D11 matrix and book a single local wallet per approved experiment."""

import argparse
import json
import sqlite3
from contextlib import closing
from dataclasses import asdict, dataclass
from hashlib import sha256
from pathlib import Path
from uuid import uuid4

from .cases import load_cases, long_cases

ROOT = Path(__file__).resolve().parents[3] / "d11-dialogue-private" / "approvals"
MAIN_KINDS = ("holdout", "long-fixed", "long-screen", "long-formal")
KINDS = MAIN_KINDS + tuple(f"{kind}-corrected" for kind in MAIN_KINDS[:3])


@dataclass(frozen=True)
class Plan:
    id: str
    kind: str
    engines: tuple[str, ...]
    cases: tuple[str, ...]
    fixture_digest: str
    attempts: int
    input_tokens: int
    output_tokens: int
    peak_micros: int

    @property
    def digest(self) -> str:
        payload = json.dumps(asdict(self), sort_keys=True, separators=(",", ":"))
        return sha256(payload.encode()).hexdigest()


def plan(kind: str, candidate: str) -> Plan:
    from .experiment import LANES, MAX_OUTPUT_PER_ATTEMPT, cost_micros

    if kind not in KINDS or candidate not in {"maibot", "sillytavern"}:
        raise ValueError("Invalid D11 study")
    corrected = kind.endswith("-corrected")
    mode = kind.removesuffix("-corrected")
    if corrected and candidate != "sillytavern":
        raise ValueError("Corrected rerun is restricted to SillyTavern")
    engines = (candidate,) if corrected else ("legacy", candidate)
    if mode == "holdout":
        cases = load_cases("holdout")
    else:
        fixtures = list(long_cases(fixed=mode == "long-fixed"))
        if mode == "long-screen":
            fixtures = fixtures[:2]
        cases = [case for _, dialogue in fixtures for case in dialogue]
    scopes = [case.id + ("-fixed" if mode == "long-fixed" else "") for case in cases]
    fixture_digest = sha256(
        json.dumps(
            [case.model_dump(mode="json") for case in cases],
            sort_keys=True,
            ensure_ascii=False,
            separators=(",", ":"),
        ).encode()
    ).hexdigest()
    lanes = [LANES[engine] for engine in engines]
    return Plan(
        f"d11-{kind}-{candidate}",
        kind,
        engines,
        tuple(scopes),
        fixture_digest,
        len(scopes) * sum(lane.attempts for lane in lanes),
        len(scopes) * sum(lane.prompt * lane.attempts for lane in lanes),
        len(scopes) * sum(lane.attempts for lane in lanes) * MAX_OUTPUT_PER_ATTEMPT,
        len(scopes)
        * sum(lane.attempts * cost_micros(lane.prompt, MAX_OUTPUT_PER_ATTEMPT) for lane in lanes),
    )


@dataclass(frozen=True)
class Authorization:
    plan: Plan
    ledger: Path
    identity: str
    max_micros: int


class Registry:
    def __init__(self, root: Path = ROOT):
        self.root = root.resolve()
        self.root.mkdir(mode=0o700, parents=True, exist_ok=True)
        self.record = self.root / "registry.sqlite3"
        if not self.record.exists() and any(self.root.glob("d11-*.sqlite3")):
            raise ValueError("Existing wallets found without their approval registry")
        if not self.record.exists():
            self.record.touch(mode=0o600, exist_ok=False)
        if self.record.is_symlink() or self.record.stat().st_mode & 0o077:
            raise ValueError("Approval registry must be private")
        with closing(sqlite3.connect(self.record)) as db:
            db.execute("""CREATE TABLE IF NOT EXISTS approval (
                id TEXT PRIMARY KEY, state TEXT NOT NULL, kind TEXT, candidate TEXT,
                plan_digest TEXT, wallet TEXT NOT NULL, identity TEXT,
                max_micros INTEGER, approval_ref TEXT NOT NULL, attempts INTEGER,
                spent INTEGER
            )""")
            db.commit()

    def authorize(self, study: Plan, max_micros: int, reference: str) -> Authorization:
        if not reference.strip() or not 0 < max_micros <= study.peak_micros:
            raise ValueError(
                "Record the author's approval and an explicit ceiling within the matrix"
            )
        identity = uuid4().hex
        wallet = self.root / f"{study.id}.sqlite3"
        with closing(sqlite3.connect(self.record)) as db:
            db.execute("BEGIN IMMEDIATE")
            if db.execute("SELECT 1 FROM approval WHERE id=?", (study.id,)).fetchone():
                raise ValueError("Experiment ID already registered")
            wallet.touch(mode=0o600, exist_ok=False)
            with closing(sqlite3.connect(wallet)) as attached:
                attached.execute("CREATE TABLE binding (identity TEXT PRIMARY KEY)")
                attached.execute("INSERT INTO binding VALUES (?)", (identity,))
                attached.commit()
            db.execute(
                """INSERT INTO approval VALUES (?, 'active', ?, ?, ?, ?, ?, ?, ?, 0, 0)""",
                (
                    study.id,
                    study.kind,
                    study.engines[-1],
                    study.digest,
                    str(wallet),
                    identity,
                    max_micros,
                    reference,
                ),
            )
            db.commit()
        return self.open(study.id)

    def open(self, identifier: str) -> Authorization:
        with closing(sqlite3.connect(self.record)) as db:
            row = db.execute(
                """SELECT kind,candidate,plan_digest,wallet,identity,max_micros
                   FROM approval WHERE id=? AND state='active'""",
                (identifier,),
            ).fetchone()
        if not row:
            raise ValueError("No active approval for this experiment ID")
        kind, candidate, digest, name, identity, max_micros = row
        study = plan(kind, candidate)
        wallet = Path(name)
        if study.digest != digest or wallet != self.root / f"{identifier}.sqlite3":
            raise ValueError("Approval no longer matches the frozen experiment")
        if not wallet.is_file() or wallet.is_symlink():
            raise ValueError("Approved wallet is missing; refusing to recreate it")
        with closing(sqlite3.connect(wallet.as_uri() + "?mode=ro", uri=True)) as db:
            try:
                valid = db.execute("SELECT identity FROM binding").fetchall() == [(identity,)]
            except sqlite3.DatabaseError as error:
                raise ValueError("Approved wallet is invalid") from error
        if not valid:
            raise ValueError("Wallet identity mismatch")
        return Authorization(study, wallet, identity, max_micros)

    def archive_round_two(self, source: Path) -> dict:
        source = source.resolve(strict=True)
        with closing(sqlite3.connect(source.as_uri() + "?mode=ro", uri=True)) as evidence:
            attempts, spent, unsettled = evidence.execute(
                """SELECT count(*),sum(cost),sum(cost IS NULL) FROM calls"""
            ).fetchone()
        if (attempts, spent, unsettled) != (72, 17848, 0):
            raise ValueError("Second-round original payment record does not match")
        with closing(sqlite3.connect(self.record)) as db:
            db.execute(
                """INSERT INTO approval (id,state,wallet,approval_ref,attempts,spent)
                   VALUES ('d11-round2-screening','sealed',?,'round2 historical evidence',?,?)""",
                (str(source), attempts, spent),
            )
            db.commit()
        return {"id": "d11-round2-screening", "attempts": attempts, "spent_micros": spent}


def main():
    parser = argparse.ArgumentParser(description=__doc__)
    commands = parser.add_subparsers(dest="command", required=True)
    for cmd in ("plan", "authorize"):
        command = commands.add_parser(cmd)
        command.add_argument("--kind", required=True, choices=KINDS)
        command.add_argument("--candidate", required=True, choices=("maibot", "sillytavern"))
        if cmd == "authorize":
            command.add_argument("--max-micros", required=True, type=int)
            command.add_argument("--approval-ref", required=True)
    archive = commands.add_parser("archive-round-two")
    archive.add_argument("--source", type=Path, required=True)
    args = parser.parse_args()
    if args.command == "archive-round-two":
        print(json.dumps(Registry().archive_round_two(args.source)))
        return
    study = plan(args.kind, args.candidate)
    if args.command == "authorize":
        Registry().authorize(study, args.max_micros, args.approval_ref)
    print(json.dumps(asdict(study) | {"fingerprint": study.digest}, ensure_ascii=False))


if __name__ == "__main__":
    main()
