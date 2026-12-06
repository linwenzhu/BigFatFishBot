import asyncio
import concurrent.futures
import sqlite3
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


def test_kimi_history_is_charged_to_its_subauthorization(tmp_path):
    ledger = AcceptanceLedger(tmp_path / "ledger.sqlite3")
    summary = ledger.summary("kimi-r1")
    assert summary.approval_spent_micros == 26_386
    assert summary.approval_requests == 10
    assert summary.approval_remaining_micros == 961_349
    assert summary.approval_remaining_requests == 10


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


def test_ledger_model_missing_usage_freezes_and_retains_reservation(tmp_path):
    class NoUsageModel:
        name = "fake"
        identity = type("Identity", (), {"provider_id": "fake-provider"})()
        rates = ModelRates(1_000_000, 1_000_000)
        capabilities = type("Caps", (), {"function_calling": True})()

        async def complete(self, messages, *, max_tokens, **options):
            return Completion("ok", 0, 0, model_version="fake")

    ledger = AcceptanceLedger(tmp_path / "ledger.sqlite3", seed_history=False)
    ledger.register(
        "fake",
        provider="fake-provider",
        profile="fake",
        model="fake",
        max_micros=100_000,
        max_requests=20,
    )
    model = LedgerModel(NoUsageModel(), ledger, "fake", "B")
    with pytest.raises(LedgerOverrun):
        asyncio.run(model.complete([{"role": "user", "content": "x"}], max_tokens=8))
    summary = ledger.summary("fake")
    assert summary.global_spent_micros > 0
    assert summary.frozen is True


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


def test_old_historical_kimi_row_is_migrated_to_subauth_without_double_count(tmp_path):
    path = tmp_path / "ledger.sqlite3"
    ledger = AcceptanceLedger(path, seed_history=False)
    with ledger._transaction() as db:
        db.execute(
            "INSERT INTO approval(id,provider,profile,model,max_micros,max_requests,created_at) VALUES('historical','mixed','mixed','mixed',0,0,1)"
        )
        db.execute(
            "INSERT INTO attempt(id,approval_id,scenario,provider,profile,model,reserved_micros,actual_micros,input_tokens,output_tokens,status,created_at,requests,note) "
            "VALUES('historical-kimi','historical','historical','mixed','mixed','mixed',26386,26386,0,0,'historical_aggregate',1,10,'old')"
        )
        db.execute(
            "INSERT INTO attempt(id,approval_id,scenario,provider,profile,model,reserved_micros,actual_micros,input_tokens,output_tokens,status,created_at,requests,note) "
            "VALUES('historical-mistral','historical','historical','mixed','mixed','mixed',12265,12265,0,0,'historical_aggregate',1,18,'old')"
        )
        db.execute("INSERT INTO meta(key,value) VALUES('history_seeded','1')")
    ledger.close()
    migrated = AcceptanceLedger(path)
    summary = migrated.summary("kimi-r1")
    assert summary.global_spent_micros == 38_651
    assert summary.approval_spent_micros == 26_386
    assert summary.approval_requests == 10
    assert summary.approval_remaining_micros == 961_349


def test_search_provider_reserves_before_network_and_keeps_failure(tmp_path):
    from scripts.d16_acceptance_ledger import LedgerSearchProvider

    class Inner:
        def __init__(self):
            self.calls = 0

        async def search(self, request):
            self.calls += 1
            if self.calls == 1:
                raise RuntimeError("upstream")
            return {"hits": [1]}

        async def fetch(self, request):
            return {"content": "x"}

    inner = Inner()
    ledger = AcceptanceLedger(tmp_path / "ledger.sqlite3", seed_history=False)
    provider = LedgerSearchProvider(inner, ledger, "search-r1", "D", operation="search")
    with pytest.raises(RuntimeError):
        asyncio.run(provider.search("q"))
    assert inner.calls == 1
    assert ledger.summary("search-r1").approval_spent_micros == 750
    asyncio.run(provider.search("q"))
    summary = ledger.summary("search-r1")
    assert summary.approval_requests == 2
    assert summary.approval_spent_micros == 1_500
    assert summary.global_spent_micros == 1_500


def test_search_provider_insufficient_budget_never_calls_network(tmp_path):
    from scripts.d16_acceptance_ledger import LedgerSearchProvider

    class Inner:
        calls = 0

        async def search(self, request):
            Inner.calls += 1
            return {}

    ledger = AcceptanceLedger(tmp_path / "ledger.sqlite3", seed_history=False)
    with ledger._transaction() as db:
        db.execute("UPDATE approval SET max_requests=1 WHERE id='search-r1'")
    provider = LedgerSearchProvider(Inner(), ledger, "search-r1", "D", operation="search")
    asyncio.run(provider.search("q"))
    with pytest.raises(LedgerBudget):
        asyncio.run(provider.search("q"))
    assert Inner.calls == 1
    ledger.freeze()
    frozen = LedgerSearchProvider(Inner(), ledger, "search-r1", "D", operation="fetch")
    with pytest.raises(LedgerFrozen):
        asyncio.run(frozen.fetch("q"))
    assert Inner.calls == 1


def test_search_concurrent_reservations_do_not_oversell(tmp_path):
    from scripts.d16_acceptance_ledger import LedgerSearchProvider

    path = tmp_path / "ledger.sqlite3"
    AcceptanceLedger(path, seed_history=False).close()
    with sqlite3.connect(path) as db:
        db.execute("UPDATE approval SET max_requests=2 WHERE id='search-r1'")

    class Inner:
        async def search(self, request):
            await asyncio.sleep(0.01)
            return {}

    def attempt():
        ledger = AcceptanceLedger(path, seed_history=False)
        provider = LedgerSearchProvider(Inner(), ledger, "search-r1", "D", operation="search")
        try:
            asyncio.run(provider.search("q"))
            return True
        except LedgerBudget:
            return False
        finally:
            ledger.close()

    with concurrent.futures.ThreadPoolExecutor(max_workers=6) as pool:
        results = list(pool.map(lambda _: attempt(), range(6)))
    assert sum(results) == 2
