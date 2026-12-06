import asyncio
import concurrent.futures
from pathlib import Path

import pytest

from bigfatfish.model import Completion, ModelRates
from scripts.d16_acceptance_ledger import (
    AcceptanceLedger,
    LedgerBudget,
    LedgerError,
    LedgerFrozen,
    LedgerModel,
    LedgerOverrun,
)


def make(path: Path, *, history=True):
    ledger = AcceptanceLedger(path, seed_history=history)
    ledger.register(
        "approval-a",
        provider="p",
        profile="r",
        model="m",
        max_micros=100_000,
        max_requests=20,
    )
    return ledger


def test_history_is_global_idempotent_and_cannot_be_reseeded(tmp_path):
    path = tmp_path / "ledger.sqlite3"
    first = AcceptanceLedger(path)
    first.register(
        "approval-a", provider="p", profile="r", model="m", max_micros=100_000, max_requests=20
    )
    summary = first.summary("approval-a")
    assert summary.global_spent_micros == 38_651
    assert summary.global_requests == 28
    assert summary.global_remaining_micros == 961_349
    first.close()
    second = AcceptanceLedger(path)
    second.register(
        "approval-a", provider="p", profile="r", model="m", max_micros=100_000, max_requests=20
    )
    assert second.summary("approval-a").global_spent_micros == 38_651
    assert second.summary("approval-a").global_requests == 28


def test_global_accumulates_across_approvals_and_scopes_reject_mismatch(tmp_path):
    ledger = make(tmp_path / "ledger.sqlite3", history=False)
    ledger.register(
        "approval-b", provider="p2", profile="r2", model="m2", max_micros=100_000, max_requests=20
    )
    attempt = ledger.reserve(
        approval_id="approval-a",
        scenario="A",
        provider="p",
        profile="r",
        model="m",
        reserved_micros=100,
    )
    with pytest.raises(LedgerError):
        ledger.reserve(
            approval_id="approval-b",
            scenario="A",
            provider="p",
            profile="r",
            model="m",
            reserved_micros=100,
        )
    ledger.settle(attempt, actual_micros=100, input_tokens=1, output_tokens=1)
    assert ledger.summary("approval-b").global_spent_micros == 100


def test_overrun_records_actual_freezes_and_never_truncates(tmp_path):
    ledger = make(tmp_path / "ledger.sqlite3", history=False)
    attempt = ledger.reserve(
        approval_id="approval-a",
        scenario="A",
        provider="p",
        profile="r",
        model="m",
        reserved_micros=100,
    )
    with pytest.raises(LedgerOverrun):
        ledger.settle(attempt, actual_micros=250, input_tokens=5, output_tokens=2)
    summary = ledger.summary("approval-a")
    assert summary.global_spent_micros == 250
    assert summary.frozen is True
    with pytest.raises(LedgerFrozen):
        ledger.reserve(
            approval_id="approval-a",
            scenario="B",
            provider="p",
            profile="r",
            model="m",
            reserved_micros=1,
        )


def test_missing_usage_keeps_reservation_and_freezes(tmp_path):
    ledger = make(tmp_path / "ledger.sqlite3", history=False)
    attempt = ledger.reserve(
        approval_id="approval-a",
        scenario="A",
        provider="p",
        profile="r",
        model="m",
        reserved_micros=500,
    )
    with pytest.raises(LedgerOverrun):
        ledger.settle(attempt, actual_micros=None, input_tokens=None, output_tokens=None)
    summary = ledger.summary("approval-a")
    assert summary.global_spent_micros == 500
    assert summary.frozen is True


def test_failure_keeps_reservation_and_approval_budget(tmp_path):
    ledger = make(tmp_path / "ledger.sqlite3", history=False)
    attempt = ledger.reserve(
        approval_id="approval-a",
        scenario="B",
        provider="p",
        profile="r",
        model="m",
        reserved_micros=500,
    )
    ledger.fail(attempt)
    summary = ledger.summary("approval-a")
    assert summary.global_spent_micros == 500
    assert summary.approval_remaining_micros == 99_500


def test_concurrent_cross_process_does_not_oversell(tmp_path):
    path = tmp_path / "ledger.sqlite3"
    seed = AcceptanceLedger(path, seed_history=False)
    seed.register(
        "approval-a", provider="p", profile="r", model="m", max_micros=1_000, max_requests=20
    )
    seed.close()

    def reserve(index):
        ledger = AcceptanceLedger(path, seed_history=False)
        try:
            return ledger.reserve(
                approval_id="approval-a",
                scenario=f"S{index}",
                provider="p",
                profile="r",
                model="m",
                reserved_micros=1_000,
            )
        except LedgerBudget:
            return None
        finally:
            ledger.close()

    with concurrent.futures.ThreadPoolExecutor(max_workers=8) as pool:
        results = list(pool.map(reserve, range(8)))
    assert sum(item is not None for item in results) == 1


def test_ledger_model_reserves_and_marks_overrun_not_truncated(tmp_path):
    class FakeModel:
        name = "fake"
        identity = type("Identity", (), {"provider_id": "fake-provider"})()
        rates = ModelRates(1_000_000, 1_000_000)
        capabilities = type("Caps", (), {"function_calling": True})()

        async def complete(self, messages, *, max_tokens, **options):
            return Completion("ok", 5, 2, model_version="fake")

    ledger = AcceptanceLedger(tmp_path / "ledger.sqlite3", seed_history=False)
    ledger.register(
        "approval-fake",
        provider="fake-provider",
        profile="fake",
        model="fake",
        max_micros=100_000,
        max_requests=20,
    )
    model = LedgerModel(FakeModel(), ledger, "approval-fake", "B")
    asyncio.run(model.complete([{"role": "user", "content": "x"}], max_tokens=8))
    assert ledger.summary("approval-fake").global_spent_micros > 0
    assert ledger.summary("approval-fake").frozen is False
