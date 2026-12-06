"""Fixed global paid-acceptance ledger for D16.

One absolute database accumulates every approval.  Reservations and settlements
are serialized with ``BEGIN IMMEDIATE``; the global 1,000,000 microUSD cap and
each approval's provider/profile/model scope are checked in the same
transaction.  A reservation is never refunded by a failure or process crash.
Actual usage above the reservation is recorded as an overrun and freezes all
future paid calls; it is never truncated to the reservation.
"""

from __future__ import annotations

import sqlite3
import time
import uuid
from contextlib import contextmanager
from dataclasses import dataclass
from pathlib import Path

GLOBAL_LIMIT_MICROS = 1_000_000
GLOBAL_LIMIT_REQUESTS = (
    54  # 20 kimi-r1 + 8 kimi-r2 + 6 deepseek-r1 + 20 mistral-era; money cap is the real control
)
HISTORICAL = (
    ("historical-mistral", "historical", 12_265, 18, "Mistral A/B/C and exploratory attempts"),
    (
        "historical-kimi",
        "kimi-r1",
        26_386,
        10,
        "Kimi A/B/C plus one failed turn_cost_limit attempt",
    ),
)
KIMI_APPROVAL = "kimi-r1"
KIMI_MAX_MICROS = 987_735
KIMI_MAX_REQUESTS = 20
# Independently verified search authorization: DeepSeek REST search/fetch is
# billed per successful request (REST_PRICE_MICROS); the task caps it at 0.10 USD.
# Round-2 Kimi sub-authorization approved by the user after kimi-r1 was exhausted.
KIMI_R2_APPROVAL = "kimi-r2"
KIMI_R2_MAX_MICROS = 300_000
KIMI_R2_MAX_REQUESTS = 8
# DeepSeek Flash sub-authorization approved by the user: 6 attempts / 0.05 USD.
# Only the test profile uses it; the production model selection stays unchanged.
DEEPSEEK_APPROVAL = "deepseek-r1"
DEEPSEEK_MAX_MICROS = 50_000
DEEPSEEK_MAX_REQUESTS = 6
SEARCH_APPROVAL = "search-r1"
SEARCH_MAX_MICROS = 100_000
SEARCH_MAX_REQUESTS = 8
SEARCH_PRICE_MICROS = 750


class LedgerError(RuntimeError):
    pass


class LedgerBudget(LedgerError):
    pass


class LedgerOverrun(LedgerError):
    pass


class LedgerFrozen(LedgerError):
    pass


@dataclass(frozen=True)
class LedgerSummary:
    approval_id: str
    global_spent_micros: int
    global_requests: int
    global_remaining_micros: int
    global_remaining_requests: int
    approval_spent_micros: int
    approval_requests: int
    approval_remaining_micros: int
    approval_remaining_requests: int
    frozen: bool


class AcceptanceLedger:
    def __init__(
        self,
        path: Path,
        *,
        global_limit_micros: int = GLOBAL_LIMIT_MICROS,
        global_limit_requests: int = GLOBAL_LIMIT_REQUESTS,
        seed_history: bool = True,
    ) -> None:
        self.path = path.expanduser().absolute()
        if (
            global_limit_micros != GLOBAL_LIMIT_MICROS
            or global_limit_requests > GLOBAL_LIMIT_REQUESTS
        ):
            raise LedgerError("global limits cannot be expanded")
        self.path.parent.mkdir(parents=True, exist_ok=True)
        self._db = sqlite3.connect(self.path, timeout=30, isolation_level=None)
        self._db.execute("PRAGMA journal_mode=WAL")
        self._db.execute("PRAGMA synchronous=FULL")
        self._init()
        with self._transaction() as db:
            db.execute(
                "INSERT OR IGNORE INTO meta(key,value) VALUES('global_limit_micros',?)",
                (str(GLOBAL_LIMIT_MICROS),),
            )
            db.execute(
                "INSERT OR IGNORE INTO meta(key,value) VALUES('global_limit_requests',?)",
                (str(GLOBAL_LIMIT_REQUESTS),),
            )
            # The request cap only tracks per-approval ceilings; the money cap is
            # the budget control and never changes.
            db.execute(
                "UPDATE meta SET value=? WHERE key='global_limit_requests' AND CAST(value AS INTEGER)<?",
                (str(GLOBAL_LIMIT_REQUESTS), GLOBAL_LIMIT_REQUESTS),
            )
            db.execute("INSERT OR IGNORE INTO meta(key,value) VALUES('frozen','0')")
            if seed_history and not self._meta(db, "history_seeded"):
                db.execute(
                    "INSERT OR IGNORE INTO approval(id,provider,profile,model,max_micros,max_requests,created_at)"
                    " VALUES('historical','mixed','mixed','mixed',0,0,?)",
                    (int(time.time()),),
                )
                db.execute(
                    "INSERT OR IGNORE INTO approval(id,provider,profile,model,max_micros,max_requests,created_at)"
                    " VALUES(?,'kimi','kimi','kimi-k3.1-pro',?,?,?)",
                    (KIMI_APPROVAL, KIMI_MAX_MICROS, KIMI_MAX_REQUESTS, int(time.time())),
                )
                for name, approval, micros, requests, note in HISTORICAL:
                    db.execute(
                        "INSERT OR IGNORE INTO attempt(id,approval_id,scenario,provider,profile,model,"
                        "reserved_micros,actual_micros,input_tokens,output_tokens,status,created_at,requests,note)"
                        " VALUES(?,?,?,?,?,?,?,?,?,?,?,?,?,?)",
                        (
                            name,
                            approval,
                            "historical",
                            "mixed",
                            "mixed",
                            "mixed",
                            micros,
                            micros,
                            0,
                            0,
                            "historical_aggregate",
                            int(time.time()),
                            requests,
                            note,
                        ),
                    )
                db.execute("INSERT INTO meta(key,value) VALUES('history_seeded','1')")
            # Idempotent migration from the old per-global seed to the correct
            # Kimi sub-authorization. Global totals are unchanged; only the
            # approval attribution moves.
            db.execute(
                "INSERT OR IGNORE INTO approval(id,provider,profile,model,max_micros,max_requests,created_at)"
                " VALUES(?,'kimi','kimi','kimi-k3.1-pro',?,?,?)",
                (KIMI_APPROVAL, KIMI_MAX_MICROS, KIMI_MAX_REQUESTS, int(time.time())),
            )
            db.execute(
                "UPDATE attempt SET approval_id=? WHERE id='historical-kimi' AND approval_id='historical'",
                (KIMI_APPROVAL,),
            )
            db.execute(
                "UPDATE approval SET max_micros=?,max_requests=? WHERE id=? AND (max_micros<? OR max_requests<?)",
                (
                    KIMI_MAX_MICROS,
                    KIMI_MAX_REQUESTS,
                    KIMI_APPROVAL,
                    KIMI_MAX_MICROS,
                    KIMI_MAX_REQUESTS,
                ),
            )
            db.execute(
                "INSERT OR IGNORE INTO approval(id,provider,profile,model,max_micros,max_requests,created_at)"
                " VALUES(?,'kimi','kimi','kimi-k3.1-pro',?,?,?)",
                (KIMI_R2_APPROVAL, KIMI_R2_MAX_MICROS, KIMI_R2_MAX_REQUESTS, int(time.time())),
            )
            db.execute(
                "INSERT OR IGNORE INTO approval(id,provider,profile,model,max_micros,max_requests,created_at)"
                " VALUES(?,'deepseek','deepseek','deepseek-flash',?,?,?)",
                (DEEPSEEK_APPROVAL, DEEPSEEK_MAX_MICROS, DEEPSEEK_MAX_REQUESTS, int(time.time())),
            )
            # Independently verified search sub-authorization (0.10 USD cap).
            db.execute(
                "INSERT OR IGNORE INTO approval(id,provider,profile,model,max_micros,max_requests,created_at)"
                " VALUES(?,'deepseek_rest','deepseek_rest','deepseek_rest',?,?,?)",
                (SEARCH_APPROVAL, SEARCH_MAX_MICROS, SEARCH_MAX_REQUESTS, int(time.time())),
            )

    def _init(self) -> None:
        self._db.executescript(
            "CREATE TABLE IF NOT EXISTS meta(key TEXT PRIMARY KEY,value TEXT NOT NULL);"
            "CREATE TABLE IF NOT EXISTS approval(id TEXT PRIMARY KEY,provider TEXT NOT NULL,profile TEXT NOT NULL,"
            "model TEXT NOT NULL,max_micros INTEGER NOT NULL,max_requests INTEGER NOT NULL,created_at INTEGER NOT NULL);"
            "CREATE TABLE IF NOT EXISTS attempt(id TEXT PRIMARY KEY,approval_id TEXT NOT NULL,scenario TEXT NOT NULL,"
            "provider TEXT NOT NULL,profile TEXT NOT NULL,model TEXT NOT NULL,reserved_micros INTEGER NOT NULL,"
            "actual_micros INTEGER,input_tokens INTEGER NOT NULL DEFAULT 0,output_tokens INTEGER NOT NULL DEFAULT 0,"
            "status TEXT NOT NULL,created_at INTEGER NOT NULL,requests INTEGER NOT NULL DEFAULT 1,note TEXT NOT NULL DEFAULT '');"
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

    @staticmethod
    def _meta(db, key: str) -> str | None:
        row = db.execute("SELECT value FROM meta WHERE key=?", (key,)).fetchone()
        return row[0] if row else None

    def register(
        self,
        approval_id: str,
        *,
        provider: str,
        profile: str,
        model: str,
        max_micros: int,
        max_requests: int,
    ) -> None:
        if not approval_id or approval_id in {"historical"}:
            raise LedgerError("invalid approval id")
        if (
            max_micros <= 0
            or max_micros > GLOBAL_LIMIT_MICROS
            or not 0 < max_requests <= GLOBAL_LIMIT_REQUESTS
        ):
            raise LedgerError("approval limits invalid")
        with self._transaction() as db:
            row = db.execute(
                "SELECT provider,profile,model,max_micros,max_requests FROM approval WHERE id=?",
                (approval_id,),
            ).fetchone()
            expected = (provider, profile, model, max_micros, max_requests)
            if row is None:
                db.execute(
                    "INSERT INTO approval(id,provider,profile,model,max_micros,max_requests,created_at) VALUES(?,?,?,?,?,?,?)",
                    (
                        approval_id,
                        provider,
                        profile,
                        model,
                        max_micros,
                        max_requests,
                        int(time.time()),
                    ),
                )
            elif tuple(row) != expected:
                raise LedgerError("approval scope/limits do not match the registered authorization")

    def freeze(self) -> None:
        with self._transaction() as db:
            db.execute("INSERT OR REPLACE INTO meta(key,value) VALUES('frozen','1')")

    def summary(self, approval_id: str) -> LedgerSummary:
        with self._transaction() as db:
            g = db.execute(
                "SELECT coalesce(sum(coalesce(actual_micros,reserved_micros)),0),"
                " coalesce(sum(CASE WHEN status IN ('settled','failed','reserved','overrun','unknown','historical_aggregate') AND provider<>'deepseek_rest' THEN requests ELSE 0 END),0)"
                " FROM attempt"
            ).fetchone()
            approval = db.execute(
                "SELECT max_micros,max_requests FROM approval WHERE id=?", (approval_id,)
            ).fetchone()
            if approval is None:
                raise LedgerError("approval is not registered")
            a = db.execute(
                "SELECT coalesce(sum(coalesce(actual_micros,reserved_micros)),0),"
                " coalesce(sum(CASE WHEN status IN ('settled','failed','reserved','overrun','unknown','historical_aggregate') THEN requests ELSE 0 END),0)"
                " FROM attempt WHERE approval_id=?",
                (approval_id,),
            ).fetchone()
            gl = int(self._meta(db, "global_limit_micros") or GLOBAL_LIMIT_MICROS)
            gr = int(self._meta(db, "global_limit_requests") or GLOBAL_LIMIT_REQUESTS)
            frozen = self._meta(db, "frozen") == "1"
            return LedgerSummary(
                approval_id,
                int(g[0] or 0),
                int(g[1] or 0),
                gl - int(g[0] or 0),
                gr - int(g[1] or 0),
                int(a[0] or 0),
                int(a[1] or 0),
                int(approval[0]) - int(a[0] or 0),
                int(approval[1]) - int(a[1] or 0),
                frozen,
            )

    def reserve(
        self,
        *,
        approval_id: str,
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
            if self._meta(db, "frozen") == "1":
                raise LedgerFrozen("global paid ledger is frozen")
            row = db.execute(
                "SELECT provider,profile,model,max_micros,max_requests FROM approval WHERE id=?",
                (approval_id,),
            ).fetchone()
            if row is None or (row[0], row[1], row[2]) != (provider, profile, model):
                raise LedgerError("provider/profile/model does not match the registered approval")
            max_micros, max_requests = int(row[3]), int(row[4])
            g = db.execute(
                "SELECT coalesce(sum(coalesce(actual_micros,reserved_micros)),0),"
                " coalesce(sum(CASE WHEN status IN ('settled','failed','reserved','overrun','unknown','historical_aggregate') AND provider<>'deepseek_rest' THEN requests ELSE 0 END),0)"
                " FROM attempt"
            ).fetchone()
            a = db.execute(
                "SELECT coalesce(sum(coalesce(actual_micros,reserved_micros)),0),"
                " coalesce(sum(CASE WHEN status IN ('settled','failed','reserved','overrun','unknown','historical_aggregate') THEN requests ELSE 0 END),0)"
                " FROM attempt WHERE approval_id=?",
                (approval_id,),
            ).fetchone()
            gl = int(self._meta(db, "global_limit_micros") or GLOBAL_LIMIT_MICROS)
            gr = int(self._meta(db, "global_limit_requests") or GLOBAL_LIMIT_REQUESTS)
            if int(g[0]) + reserved_micros > gl:
                raise LedgerBudget("global microUSD budget exhausted")
            if int(g[1]) + 1 > gr:
                raise LedgerBudget("global request budget exhausted")
            if int(a[0]) + reserved_micros > max_micros:
                raise LedgerBudget("approval microUSD budget exhausted")
            if int(a[1]) + 1 > max_requests:
                raise LedgerBudget("approval request budget exhausted")
            db.execute(
                "INSERT INTO attempt(id,approval_id,scenario,provider,profile,model,reserved_micros,"
                "actual_micros,input_tokens,output_tokens,status,created_at,requests,note)"
                " VALUES(?,?,?,?,?,?,?,?,?,?,?,?,?,?)",
                (
                    attempt_id,
                    approval_id,
                    scenario,
                    provider,
                    profile,
                    model,
                    reserved_micros,
                    None,
                    input_tokens,
                    output_tokens,
                    "reserved",
                    int(time.time()),
                    1,
                    "",
                ),
            )
        return attempt_id

    def settle(
        self,
        attempt_id: str,
        *,
        actual_micros: int | None,
        input_tokens: int | None,
        output_tokens: int | None,
        status: str = "settled",
    ) -> None:
        if status not in {"settled", "failed"}:
            raise ValueError("invalid settlement")
        problem: str | None = None
        with self._transaction() as db:
            row = db.execute(
                "SELECT approval_id,reserved_micros,status FROM attempt WHERE id=?", (attempt_id,)
            ).fetchone()
            if row is None:
                raise LedgerError("attempt is missing")
            approval_id, reserved, current = row
            if current != "reserved":
                raise LedgerError("attempt is already settled")
            if actual_micros is None or input_tokens is None or output_tokens is None:
                # Never settle unknown usage as zero. Keep the reservation and
                # freeze further paid calls; commit this state before raising.
                db.execute(
                    "UPDATE attempt SET status='unknown',actual_micros=reserved_micros WHERE id=?",
                    (attempt_id,),
                )
                db.execute("INSERT OR REPLACE INTO meta(key,value) VALUES('frozen','1')")
                problem = "usage is missing; reservation retained and ledger frozen"
            elif actual_micros < 0:
                raise ValueError("negative actual cost")
            elif actual_micros > int(reserved):
                db.execute(
                    "UPDATE attempt SET status='overrun',actual_micros=?,input_tokens=?,output_tokens=? WHERE id=?",
                    (actual_micros, input_tokens, output_tokens, attempt_id),
                )
                db.execute("INSERT OR REPLACE INTO meta(key,value) VALUES('frozen','1')")
                problem = f"actual cost {actual_micros} exceeded reservation {reserved}"
            else:
                db.execute(
                    "UPDATE attempt SET status=?,actual_micros=?,input_tokens=?,output_tokens=? WHERE id=?",
                    (status, actual_micros, input_tokens, output_tokens, attempt_id),
                )
        if problem is not None:
            raise LedgerOverrun(problem)

    def fail(self, attempt_id: str, *, input_tokens: int = 0, output_tokens: int = 0) -> None:
        """Failed/cancelled calls keep the full reservation; never refunded."""
        with self._transaction() as db:
            row = db.execute(
                "SELECT reserved_micros,status FROM attempt WHERE id=?", (attempt_id,)
            ).fetchone()
            if row is None:
                raise LedgerError("attempt is missing")
            if row[1] != "reserved":
                raise LedgerError("attempt is already settled")
            db.execute(
                "UPDATE attempt SET status='failed',actual_micros=?,input_tokens=?,output_tokens=? WHERE id=?",
                (int(row[0]), input_tokens, output_tokens, attempt_id),
            )

    def close(self) -> None:
        self._db.close()


class LedgerModel:
    """Reserve worst-case cost before every provider attempt; never truncate overruns."""

    def __init__(
        self,
        model,
        ledger: AcceptanceLedger,
        approval_id: str,
        scenario: str,
        *,
        profile: str | None = None,
    ) -> None:
        self._model = model
        self._ledger = ledger
        self._approval_id = approval_id
        self._scenario = scenario
        self._profile = profile or getattr(model, "name", "unknown")

    def set_scenario(self, scenario: str) -> None:
        self._scenario = scenario

    def __getattr__(self, name):
        return getattr(self._model, name)

    async def complete(self, messages, *, max_tokens: int, **options):
        from bigfatfish.budget import model_input_bound

        identity = getattr(self._model, "identity", None)
        provider = getattr(identity, "provider_id", "unknown")
        profile = self._profile
        rates = getattr(self._model, "rates", None)
        if rates is None or rates.input <= 0 or rates.output <= 0:
            raise LedgerError("model has no trusted rates")
        input_bound = model_input_bound(messages, options)
        output_bound = getattr(self._model, "output_bound", lambda n: n)(max_tokens)
        reserved = rates.cost(input_bound, output_bound)
        attempt = self._ledger.reserve(
            approval_id=self._approval_id,
            scenario=self._scenario,
            provider=str(provider),
            profile=str(profile),
            model=str(getattr(self._model, "name", "unknown")),
            reserved_micros=reserved,
            input_tokens=input_bound,
            output_tokens=output_bound,
        )
        try:
            result = await self._model.complete(messages, max_tokens=max_tokens, **options)
        except BaseException:
            self._ledger.fail(attempt)
            raise
        prompt_tokens = getattr(result, "prompt_tokens", None)
        completion_tokens = getattr(result, "completion_tokens", None)
        # A non-empty provider request cannot have zero prompt tokens. Treat
        # <=0/missing/non-integer values as unknown, not as a trusted zero.
        measured = (
            type(prompt_tokens) is int
            and type(completion_tokens) is int
            and prompt_tokens > 0
            and completion_tokens >= 0
            and getattr(result, "usage_measured", True) is not False
        )
        if not measured:
            self._ledger.settle(
                attempt,
                actual_micros=None,
                input_tokens=None,
                output_tokens=None,
            )
            return result
        actual = rates.cost(
            prompt_tokens,
            completion_tokens,
            cached=getattr(result, "cached_input_tokens", None),
            write=getattr(result, "cache_write_tokens", None),
        )
        self._ledger.settle(
            attempt,
            actual_micros=actual,
            input_tokens=prompt_tokens,
            output_tokens=completion_tokens,
        )
        return result


class LedgerSearchProvider:
    """Wrap the real DeepSeek REST search/fetch boundary with a ledger reservation.

    Every dispatched external search/fetch attempt reserves the fixed per-request
    price before the network call and settles at that price afterwards (a failed
    or unknown-billing response may still be charged).  An exception keeps the
    full reservation.  Internal retries inside ``NetworkTurn`` each go through
    this wrapper, so every actual external attempt is constrained.
    """

    def __init__(
        self, inner, ledger: AcceptanceLedger, approval_id: str, scenario: str, *, operation: str
    ) -> None:
        self._inner = inner
        self._ledger = ledger
        self._approval_id = approval_id
        self._scenario = scenario
        self._operation = operation

    def __getattr__(self, name):
        return getattr(self._inner, name)

    async def _run(self, method: str, request):
        attempt = self._ledger.reserve(
            approval_id=self._approval_id,
            scenario=f"{self._scenario}:{self._operation}",
            provider="deepseek_rest",
            profile="deepseek_rest",
            model="deepseek_rest",
            reserved_micros=SEARCH_PRICE_MICROS,
        )
        try:
            response = await getattr(self._inner, method)(request)
        except BaseException:
            self._ledger.fail(attempt)
            raise
        self._ledger.settle(
            attempt,
            actual_micros=SEARCH_PRICE_MICROS,
            input_tokens=0,
            output_tokens=0,
        )
        return response

    async def search(self, request):
        return await self._run("search", request)

    async def fetch(self, request):
        return await self._run("fetch", request)
