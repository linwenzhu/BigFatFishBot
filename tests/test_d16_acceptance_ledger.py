import asyncio
import concurrent.futures
from pathlib import Path

import pytest

from bigfatfish.model import Completion, ModelRates
from scripts.d16_acceptance_ledger import (
    AcceptanceLedger,
    LedgerBudget,
    LedgerError,
    LedgerModel,
)


def ledger(path: Path, *, seed=True, max_requests=20, max_micros=1_000_000):
    return AcceptanceLedger(
        path,
        "approval-test",
        max_micros=max_micros,
        max_requests=max_requests,
        seed_history=seed,
    )


def test_historical_ledger_preserves_18_attempts_and_two_remaining(tmp_path):
    book = ledger(tmp_path / "ledger.sqlite3")
    summary = book.summary()
    assert summary.spent_micros == 12_265
    assert summary.requests == 18
    assert summary.remaining_micros == 987_735
    assert summary.remaining_requests == 2


def test_budget_is_atomic_and_cross_process_persistent(tmp_path):
    path = tmp_path / "ledger.sqlite3"
    book = ledger(path, seed=False, max_requests=1)
    first = book.reserve(scenario="A", provider="p", profile="r", model="m", reserved_micros=100)
    book2 = ledger(path, seed=False, max_requests=1, max_micros=1_000_000)
    with pytest.raises(LedgerBudget):
        book2.reserve(scenario="B", provider="p", profile="r", model="m", reserved_micros=100)
    book.settle(first, settled_micros=40, input_tokens=2, output_tokens=1)
    assert book.summary().spent_micros == 40


def test_failed_reservation_is_not_refunded(tmp_path):
    book = ledger(tmp_path / "ledger.sqlite3", seed=False, max_requests=3)
    attempt = book.reserve(scenario="B", provider="p", profile="r", model="m", reserved_micros=500)
    book.fail(attempt)
    summary = book.summary()
    assert summary.spent_micros == 500
    assert summary.remaining_requests == 2
    with pytest.raises(LedgerError):
        book.settle(attempt, settled_micros=0, input_tokens=0, output_tokens=0)


def test_concurrent_reservations_do_not_oversell(tmp_path):
    path = tmp_path / "ledger.sqlite3"
    ledger(path, seed=False, max_requests=1, max_micros=1_000_000).close()

    def reserve():
        book = ledger(path, seed=False, max_requests=1, max_micros=1_000_000)
        try:
            return book.reserve(
                scenario="C", provider="p", profile="r", model="m", reserved_micros=100
            )
        except LedgerBudget:
            return None
        finally:
            book.close()

    with concurrent.futures.ThreadPoolExecutor(max_workers=8) as pool:
        results = list(pool.map(lambda _: reserve(), range(8)))
    assert sum(item is not None for item in results) == 1


def test_ledger_model_reserves_before_supplier_and_settles(tmp_path):
    class FakeModel:
        name = "fake"
        identity = type("Identity", (), {"provider_id": "fake-provider"})()
        rates = ModelRates(1_000_000, 1_000_000)
        capabilities = type("Caps", (), {"function_calling": True})()

        async def complete(self, messages, *, max_tokens, **options):
            return Completion("ok", 10, 3, model_version="fake")

    book = ledger(tmp_path / "ledger.sqlite3", seed=False, max_requests=2)
    model = LedgerModel(FakeModel(), book, "B")

    async def run():
        result = await model.complete([{"role": "user", "content": "2+2"}], max_tokens=8)
        assert result.text == "ok"
        return result

    asyncio.run(run())
    summary = book.summary()
    assert summary.requests == 1
    assert summary.spent_micros > 0
