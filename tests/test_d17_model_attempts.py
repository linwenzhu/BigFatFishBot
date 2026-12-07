from types import SimpleNamespace

import httpx
import pytest

from bigfatfish.budget import BudgetExceeded, GlobalModelBudget, ModelBudget
from bigfatfish.model import Completion, ModelRates, ModelUnavailable
from bigfatfish.providers.compatible import CompatibleProvider
from bigfatfish.store import Store


@pytest.mark.parametrize("outcome", [500, 429, 307, "connect", "read", "drop", "json"])
async def test_compatible_posts_once_and_never_logs_upstream_text(outcome, caplog):
    marker = "private-sentinel-never-log"
    calls = []

    def fake(request):
        calls.append(request.method)
        if outcome in {"connect", "read", "drop"}:
            raise {
                "connect": httpx.ConnectTimeout,
                "read": httpx.ReadTimeout,
                "drop": httpx.RemoteProtocolError,
            }[outcome](marker)
        if outcome == "json":
            return httpx.Response(200, text=marker)
        return httpx.Response(outcome, headers={"Location": "https://wrong.test"}, json=marker)

    async with httpx.AsyncClient(transport=httpx.MockTransport(fake)) as http:
        model = CompatibleProvider.__new__(CompatibleProvider)
        model.http, model.base = http, "https://example.test"
        model.timeout, model.headers = 1, {}
        with pytest.raises(ModelUnavailable) as error:
            await model.request("POST", "/chat/completions")
    assert calls == ["POST"]
    assert marker not in str(error.value) + caplog.text


async def test_duplicate_settlement_and_overrun_freeze_both_channels():
    class Fake:
        name = "fixture"
        rates = ModelRates(1_000_000, 1_000_000)

        async def complete(self, messages, **options):
            return Completion("fixture", 10, 40)

    settings = SimpleNamespace(
        global_daily_cost_micros=100_000,
        global_daily_requests=4,
        global_daily_tokens=100_000,
        user_daily_requests=4,
        user_daily_tokens=10_000,
    )
    async with Store.open(":memory:") as qq, Store.open(":memory:") as ilink:
        shared = GlobalModelBudget((qq, ilink), (4, 100_000, 100_000))
        first, second = (ModelBudget(store, Fake(), settings) for store in (qq, ilink))
        first.global_budget = second.global_budget = shared
        with pytest.raises(ModelUnavailable, match="model_usage_overrun"):
            await first.complete("user", [], max_tokens=10)
        [(attempt, day, state)] = await qq._rows("SELECT id,day,state FROM d17_model_attempts")
        assert state == "overrun"
        before = await qq.model_budget_totals(day)
        assert not await qq.settle_model(
            day, "user", 100, 100, meter=(attempt, 10, 40, 50, None, None, None, None)
        )
        assert await qq.model_budget_totals(day) == before
        with pytest.raises(BudgetExceeded):
            await second.complete("other", [], max_tokens=10)
