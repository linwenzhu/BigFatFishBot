"""Persistent, process-safe budget ledger for D16 provider acceptance."""

from __future__ import annotations

import sqlite3
import time
import uuid
from contextlib import contextmanager
from dataclasses import dataclass
from pathlib import Path
from typing import Any

HARD_LIMIT_MICROS = 1_000_000
HARD_REQUEST_LIMIT = 20
HISTORICAL_MICROS = 12_265
HISTORICAL_REQUESTS = 18


class LedgerError(RuntimeError):
    pass


class LedgerBudget(LedgerError):
    pass


@dataclass(frozen=True)
class LedgerSummary:
    approval_id: str
    spent_micros: int
    reserved_micros: int
    requests: int
    remaining_micros: int
    remaining_requests: int


class AcceptanceLedger:
    """One approval-wide ledger. Reservations are committed before a supplier call."""

    def __init__(
        self,
        path: Path,
        approval_id: str,
        *,
        max_micros: int = HARD_LIMIT_MICROS,
        max_requests: int = HARD_REQUEST_LIMIT,
        seed_history: bool = True,
    ) -> None:
        if not approval_id or len(approval_id) > 96:
            raise ValueError("approval_id is required")
        if not 0 < max_micros <= HARD_LIMIT_MICROS:
            raise ValueError("max_micros is outside the approved hard limit")
        if not 0 < max_requests <= HARD_REQUEST_LIMIT:
            raise ValueError("max_requests is outside the approved hard limit")
        self.path = path
        self.approval_id = approval_id
        self.max_micros = max_micros
        self.max_requests = max_requests
        path.parent.mkdir(parents=True, exist_ok=True)
        self._db = sqlite3.connect(path, timeout=30, isolation_level=None)
        self._db.execute("PRAGMA journal_mode=WAL")
        self._db.execute("PRAGMA synchronous=FULL")
        self._init()
        with self._transaction() as db:
            row = db.execute("SELECT * FROM approval WHERE id=?", (approval_id,)).fetchone()
            if row is None:
                db.execute(
                    "INSERT INTO approval(id,created_at,max_micros,max_requests) VALUES(?,?,?,?)",
                    (approval_id, int(time.time()), max_micros, max_requests),
                )
                if seed_history:
                    db.execute(
                        "INSERT INTO attempt(id,approval_id,scenario,attempt,provider,profile,model,"
                        "reserved_micros,settled_micros,input_tokens,output_tokens,status,created_at,note,requests)"
                        " VALUES(?,?,?,?,?,?,?,?,?,?,?,?,?,?,?)",
                        (
                            "historical-" + approval_id,
                            approval_id,
                            "historical",
                            "historical",
                            "mixed",
                            "mixed",
                            "mixed",
                            HISTORICAL_MICROS,
                            HISTORICAL_MICROS,
                            0,
                            0,
                            "historical_aggregate",
                            int(time.time()),
                            "aggregate from prior D16 paid attempts; no per-attempt detail available",
                            HISTORICAL_REQUESTS,
                        ),
                    )
            else:
                if int(row[2]) != max_micros or int(row[3]) != max_requests:
                    raise LedgerError("ledger approval limits do not match")

    def _init(self) -> None:
        self._db.executescript(
            "CREATE TABLE IF NOT EXISTS approval("
            "id TEXT PRIMARY KEY, created_at INTEGER NOT NULL, max_micros INTEGER NOT NULL, "
            "max_requests INTEGER NOT NULL);"
            "CREATE TABLE IF NOT EXISTS attempt("
            "id TEXT PRIMARY KEY, approval_id TEXT NOT NULL, scenario TEXT NOT NULL, "
            "attempt TEXT NOT NULL, provider TEXT NOT NULL, profile TEXT NOT NULL, model TEXT NOT NULL, "
            "reserved_micros INTEGER NOT NULL, settled_micros INTEGER, input_tokens INTEGER NOT NULL DEFAULT 0, "
            "output_tokens INTEGER NOT NULL DEFAULT 0, status TEXT NOT NULL, created_at INTEGER NOT NULL, note TEXT NOT NULL DEFAULT '', requests INTEGER NOT NULL DEFAULT 1);"
        )

    @contextmanager
    def _transaction(self):
        self._db.execute("BEGIN IMMEDIATE")
        try:
            yield self._db
            self._db.execute("COMMIT")
        except BaseException:
            self._db.execute("ROLLBACK")
            raise

    def summary(self) -> LedgerSummary:
        with self._transaction() as db:
            row = db.execute(
                "SELECT coalesce(sum(CASE WHEN status IN ('settled','failed') THEN settled_micros ELSE reserved_micros END),0),"
                " coalesce(sum(CASE WHEN status IN ('settled','failed','reserved','historical_aggregate') THEN requests ELSE 0 END),0)"
                " FROM attempt WHERE approval_id=?",
                (self.approval_id,),
            ).fetchone()
            spent = int(row[0] or 0)
            requests = int(row[1] or 0)
            approval = db.execute(
                "SELECT max_micros,max_requests FROM approval WHERE id=?", (self.approval_id,)
            ).fetchone()
            if approval is None:
                raise LedgerError("approval is missing")
            return LedgerSummary(
                self.approval_id,
                spent,
                0,
                requests,
                int(approval[0]) - spent,
                int(approval[1]) - requests,
            )

    def reserve(
        self,
        *,
        scenario: str,
        provider: str,
        profile: str,
        model: str,
        reserved_micros: int,
        input_tokens: int = 0,
        output_tokens: int = 0,
    ) -> str:
        if reserved_micros < 0 or not scenario:
            raise ValueError("invalid reservation")
        attempt_id = uuid.uuid4().hex
        with self._transaction() as db:
            approval = db.execute(
                "SELECT max_micros,max_requests FROM approval WHERE id=?", (self.approval_id,)
            ).fetchone()
            if approval is None:
                raise LedgerError("approval is missing")
            used = db.execute(
                "SELECT coalesce(sum(CASE WHEN status IN ('settled','failed') THEN settled_micros ELSE reserved_micros END),0),"
                " coalesce(sum(CASE WHEN status IN ('settled','failed','reserved','historical_aggregate') THEN requests ELSE 0 END),0)"
                " FROM attempt WHERE approval_id=?",
                (self.approval_id,),
            ).fetchone()
            if int(used[0]) + reserved_micros > int(approval[0]):
                raise LedgerBudget("approval microUSD budget exhausted")
            if int(used[1]) + 1 > int(approval[1]):
                raise LedgerBudget("approval request budget exhausted")
            db.execute(
                "INSERT INTO attempt(id,approval_id,scenario,attempt,provider,profile,model,reserved_micros,"
                "settled_micros,input_tokens,output_tokens,status,created_at,note,requests) "
                "VALUES(?,?,?,?,?,?,?,?,?,?,?,?,?,?,?)",
                (
                    attempt_id,
                    self.approval_id,
                    scenario,
                    "attempt",
                    provider,
                    profile,
                    model,
                    reserved_micros,
                    None,
                    input_tokens,
                    output_tokens,
                    "reserved",
                    int(time.time()),
                    "",
                    1,
                ),
            )
        return attempt_id

    def settle(
        self,
        attempt_id: str,
        *,
        settled_micros: int,
        input_tokens: int,
        output_tokens: int,
        status: str = "settled",
    ) -> None:
        if status not in {"settled", "failed"}:
            raise ValueError("invalid settlement status")
        if settled_micros < 0:
            raise ValueError("settled cost cannot be negative")
        with self._transaction() as db:
            row = db.execute(
                "SELECT reserved_micros,status FROM attempt WHERE id=? AND approval_id=?",
                (attempt_id, self.approval_id),
            ).fetchone()
            if row is None:
                raise LedgerError("attempt is missing")
            if row[1] != "reserved":
                raise LedgerError("attempt is already settled")
            if settled_micros > int(row[0]):
                raise LedgerError("settled cost exceeds worst-case reservation")
            db.execute(
                "UPDATE attempt SET settled_micros=?,input_tokens=?,output_tokens=?,status=? WHERE id=?",
                (settled_micros, input_tokens, output_tokens, status, attempt_id),
            )

    def fail(self, attempt_id: str, *, input_tokens: int = 0, output_tokens: int = 0) -> None:
        """A failed call keeps its full reservation; it is never refunded."""
        with self._transaction() as db:
            row = db.execute(
                "SELECT reserved_micros,status FROM attempt WHERE id=? AND approval_id=?",
                (attempt_id, self.approval_id),
            ).fetchone()
            if row is None:
                raise LedgerError("attempt is missing")
            if row[1] != "reserved":
                raise LedgerError("attempt is already settled")
            db.execute(
                "UPDATE attempt SET settled_micros=reserved_micros,input_tokens=?,output_tokens=?,status='failed' WHERE id=?",
                (input_tokens, output_tokens, attempt_id),
            )

    def close(self) -> None:
        self._db.close()


class LedgerModel:
    """Delegate a ChatModel, reserving the worst-case cost before every call."""

    def __init__(self, model: Any, ledger: AcceptanceLedger, scenario: str) -> None:
        self._model = model
        self._ledger = ledger
        self._scenario = scenario
        self.reservations: list[str] = []

    def __getattr__(self, name: str) -> Any:
        return getattr(self._model, name)

    async def complete(self, messages, *, max_tokens: int, **options):
        from bigfatfish.budget import model_input_bound

        identity = getattr(self._model, "identity", None)
        provider = getattr(identity, "provider_id", "unknown")
        profile = getattr(self._model, "name", "unknown")
        rates = getattr(self._model, "rates", None)
        if rates is None:
            raise LedgerError("model has no trusted rates")
        input_bound = model_input_bound(messages, options)
        output_bound = getattr(self._model, "output_bound", lambda n: n)(max_tokens)
        reserved = rates.cost(input_bound, output_bound)
        attempt = self._ledger.reserve(
            scenario=self._scenario,
            provider=str(provider),
            profile=str(profile),
            model=str(getattr(self._model, "name", "unknown")),
            reserved_micros=reserved,
            input_tokens=input_bound,
            output_tokens=output_bound,
        )
        self.reservations.append(attempt)
        try:
            result = await self._model.complete(messages, max_tokens=max_tokens, **options)
        except BaseException:
            self._ledger.fail(attempt)
            raise
        actual = rates.cost(
            int(getattr(result, "prompt_tokens", 0) or 0),
            int(getattr(result, "completion_tokens", 0) or 0),
            cached=getattr(result, "cached_input_tokens", None),
            write=getattr(result, "cache_write_tokens", None),
        )
        self._ledger.settle(
            attempt,
            settled_micros=min(actual, reserved),
            input_tokens=int(getattr(result, "prompt_tokens", 0) or 0),
            output_tokens=int(getattr(result, "completion_tokens", 0) or 0),
        )
        return result
