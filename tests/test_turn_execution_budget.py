"""S208: one merged turn shares request, token and cost limits.

Only synthetic providers are used; no real model or paid endpoint is contacted.
"""

import asyncio
from dataclasses import replace
from types import SimpleNamespace

import pytest
from test_agent_tools import Model as SearchProvider
from test_agent_tools import approved

from bigfatfish.agent.runtime import AgentRuntime, EvidenceContext
from bigfatfish.agent.tools import CalcArgs, Context, Registry, Result, Tool, calculate
from bigfatfish.bot import LIMIT_ERROR, Bot
from bigfatfish.budget import (
    BudgetExceeded,
    GlobalModelBudget,
    ModelBudget,
    TurnExecutionBudget,
    model_input_bound,
)
from bigfatfish.conversation import EngineManager, GenerationRequest
from bigfatfish.conversation_context import TurnLimits
from bigfatfish.model import Completion, ModelRates, ModelUnavailable
from bigfatfish.settings import Settings
from bigfatfish.store import Store

MESSAGES = [{"role": "user", "content": "测试"}]


class FakeProvider:
    name = "fake-provider"

    def __init__(self, results=(), *, fail_times=0, rates=None):
        self.results = list(results)
        self.fail_times = fail_times
        self.calls = []
        if rates is not None:
            self.rates = rates

    async def complete(self, messages, *, max_tokens, **options):
        self.calls.append({"messages": messages, "max_tokens": max_tokens, "options": options})
        if self.fail_times:
            self.fail_times -= 1
            raise ModelUnavailable("synthetic_failure")
        if self.results:
            return self.results.pop(0)
        return Completion("ok", 10, 5)


def turn(**overrides):
    values = dict(
        turn_id="turn-synthetic",
        request_limit=4,
        token_limit=100_000,
        cost_limit_micros=1_000_000,
        final_reply_reserved_requests=1,
    )
    values.update(overrides)
    return TurnExecutionBudget(**values)


async def test_turn_budget_caps_requests_and_keeps_one_final_slot():
    provider = FakeProvider()
    async with Store.open(":memory:") as store:
        budget = ModelBudget(store, provider, Settings(_env_file=None))
        plan = turn()
        for _ in range(3):
            await budget.complete("a", MESSAGES, max_tokens=64, purpose="tool_plan", turn=plan)
        assert plan.remaining_requests == 1
        with pytest.raises(BudgetExceeded):
            await budget.complete("a", MESSAGES, max_tokens=64, purpose="tool_plan", turn=plan)
        assert len(provider.calls) == 3
        await budget.complete("a", MESSAGES, max_tokens=64, purpose="final_reply", turn=plan)
        assert plan.request_attempts == plan.request_limit == 4
        assert plan.per_purpose == {"tool_plan": 3, "final_reply": 1}
        with pytest.raises(BudgetExceeded):
            await budget.complete("a", MESSAGES, max_tokens=64, purpose="final_reply", turn=plan)
        assert len(provider.calls) == 4


async def test_final_reply_hold_is_reserved_before_planning():
    provider = FakeProvider()
    async with Store.open(":memory:") as store:
        budget = ModelBudget(store, provider, Settings(_env_file=None))
        plan = turn()
        assert plan.hold_final_reply(500, 7) is True
        assert plan.reserved_tokens == 500
        assert plan.reserved_cost_micros == 7
        for _ in range(3):
            await budget.complete("a", MESSAGES, max_tokens=64, purpose="tool_plan", turn=plan)
        with pytest.raises(BudgetExceeded):
            await budget.complete("a", MESSAGES, max_tokens=64, purpose="tool_plan", turn=plan)
        await budget.complete("a", MESSAGES, max_tokens=64, purpose="chat", turn=plan)
        assert plan.request_attempts == 4
        assert plan.final_reply_hold_consumed is True
        assert len(provider.calls) == 4


async def test_unreservable_final_reply_closes_planning():
    plan = turn(token_limit=10)
    assert plan.hold_final_reply(11, 0) is False
    plan.skip_planning()
    with pytest.raises(BudgetExceeded):
        plan.reserve("tool_plan", 1, 0)


async def test_token_cap_denies_before_the_provider_call():
    provider = FakeProvider()
    settings = Settings(_env_file=None)
    plan = turn(token_limit=model_input_bound(MESSAGES, {}) + 64 - 1)
    async with Store.open(":memory:") as store:
        budget = ModelBudget(store, provider, settings)
        with pytest.raises(BudgetExceeded):
            await budget.complete("a", MESSAGES, max_tokens=64, purpose="tool_plan", turn=plan)
        assert provider.calls == []
        assert plan.request_attempts == 0


async def test_cost_cap_denies_before_the_provider_call():
    provider = FakeProvider(rates=ModelRates(1_000_000, 1_000_000))
    settings = Settings(
        _env_file=None,
        input_price_micros_per_million=1_000_000,
        output_price_micros_per_million=1_000_000,
    )
    plan = turn(cost_limit_micros=1)
    async with Store.open(":memory:") as store:
        budget = ModelBudget(store, provider, settings)
        with pytest.raises(BudgetExceeded):
            await budget.complete("a", MESSAGES, max_tokens=64, purpose="tool_plan", turn=plan)
        assert provider.calls == []
        assert plan.reserved_cost_micros == 0


async def test_failed_attempt_keeps_request_and_reservation():
    provider = FakeProvider(fail_times=1)
    async with Store.open(":memory:") as store:
        budget = ModelBudget(store, provider, Settings(_env_file=None))
        plan = turn()
        with pytest.raises(ModelUnavailable):
            await budget.complete("a", MESSAGES, max_tokens=64, purpose="tool_plan", turn=plan)
        assert plan.request_attempts == 1
        assert plan.reserved_tokens > 0
        assert plan.per_purpose == {"tool_plan": 1}
        await budget.complete("a", MESSAGES, max_tokens=64, purpose="tool_plan", turn=plan)
        assert plan.request_attempts == 2
        assert plan.per_purpose == {"tool_plan": 2}
        assert len(provider.calls) == 2


async def test_user_channel_and_cross_channel_daily_exhaustion():
    # User layer.
    user_provider = FakeProvider()
    async with Store.open(":memory:") as store:
        settings = Settings(_env_file=None, user_daily_requests=1, global_daily_requests=100)
        budget = ModelBudget(store, user_provider, settings)
        await budget.complete("a", MESSAGES, max_tokens=64)
        with pytest.raises(BudgetExceeded):
            await budget.complete("a", MESSAGES, max_tokens=64)
        assert len(user_provider.calls) == 1

    # Channel layer: this store's anonymous global row.
    channel_provider = FakeProvider()
    async with Store.open(":memory:") as store:
        settings = Settings(_env_file=None, user_daily_requests=100, global_daily_requests=1)
        budget = ModelBudget(store, channel_provider, settings)
        await budget.complete("a", MESSAGES, max_tokens=64)
        with pytest.raises(BudgetExceeded):
            await budget.complete("b", MESSAGES, max_tokens=64)
        assert len(channel_provider.calls) == 1

    # Cross-channel layer shared by the two process-owned stores.
    first_provider = FakeProvider()
    second_provider = FakeProvider()
    async with Store.open(":memory:") as first, Store.open(":memory:") as second:
        settings = Settings(_env_file=None)
        coordinator = GlobalModelBudget((first, second), (1, 1_000_000, 0))
        first_budget = ModelBudget(first, first_provider, settings)
        second_budget = ModelBudget(second, second_provider, settings)
        first_budget.global_budget = coordinator
        second_budget.global_budget = coordinator
        await first_budget.complete("a", MESSAGES, max_tokens=64)
        with pytest.raises(BudgetExceeded):
            await second_budget.complete("b", MESSAGES, max_tokens=64)
        assert len(first_provider.calls) == 1
        assert second_provider.calls == []


class FakePiUnavailable:
    available = True

    async def plan(self, **kwargs):
        from bigfatfish.agent.pi_runtime import PiUnavailable

        raise PiUnavailable("startup_failed")


async def test_pi_fallback_reuses_the_same_turn_budget():
    provider = FakeProvider([Completion("done", 10, 5)])
    async with Store.open(":memory:") as store:
        settings = Settings(
            _env_file=None, agent_model_loops=2, agent_tool_calls=2, agent_timeout=5
        )
        agent = object.__new__(AgentRuntime)
        agent.settings = settings
        agent.store = store
        agent.model_slots = asyncio.Semaphore(1)
        agent.budget = ModelBudget(store, provider, settings)
        agent.pi_runtime = FakePiUnavailable()
        agent.runtime_mode = "pi"
        plan = turn(request_limit=3)
        # A preceding retrieval/planning call already spent one request.
        await agent.budget.complete(
            "u", MESSAGES, max_tokens=32, purpose="plot_evidence", turn=plan
        )
        evidence = EvidenceContext()
        registry = Registry(Tool("calculator", "math", CalcArgs, calculate, "numeric"))
        ctx = Context("u", "p", "r", frozenset({"calculator"}), "Asia/Shanghai", 2)
        target = SimpleNamespace(kind="calculation_plan", raw="2+2")

        async def invoke(name, raw):
            return Result("4")

        async def authorized():
            return True

        await agent.plan(
            "u",
            target,
            ctx,
            registry,
            evidence,
            invoke,
            authorized,
            1,
            turn=plan,
        )
        assert evidence.fallback is True
        assert plan.request_attempts == 2
        assert plan.per_purpose == {"plot_evidence": 1, "tool_plan": 1}
        assert len(provider.calls) == 2


def request_for(turn_id):
    return GenerationRequest(
        user="a",
        persona="p",
        version=1,
        turn_id=turn_id,
        text="你好",
        events=frozenset(),
        make_prompt=lambda structured: [{"role": "user", "content": "prompt"}],
        max_tokens=64,
        model_options={},
        narrative=False,
        plot=False,
        director=False,
        purpose="chat",
        limits=TurnLimits(2, 100_000, 1_000_000),
    )


class FailingSillyTavern:
    engine_version = "synthetic-st"

    def __init__(self, provider):
        self.provider = provider

    async def generate(self, request, budget):
        await budget.complete(request.user, [{"role": "user", "content": "st"}], max_tokens=64)
        raise ModelUnavailable("synthetic_st_failure")

    async def close(self):
        pass


async def test_sillytavern_attempt_is_not_reset_by_legacy_fallback():
    provider = FakeProvider()
    async with Store.open(":memory:") as store:
        settings = Settings(_env_file=None)
        budget = ModelBudget(store, provider, settings)
        manager = EngineManager(
            {},
            factories={
                "sillytavern": lambda _persona, _version: FailingSillyTavern(provider),
            },
        )
        plan = turn()
        with pytest.raises(ModelUnavailable):
            await manager.generate(
                replace(request_for(plan.turn_id), engine="sillytavern"),
                budget,
                execution=plan,
            )
        assert plan.request_attempts == 1
        legacy = await manager.generate(
            replace(request_for(plan.turn_id), engine="legacy"),
            budget,
            execution=plan,
        )
        assert legacy.engine == "legacy"
        assert plan.request_attempts == 2
        assert len(provider.calls) == 2


async def test_ordinary_chat_keeps_one_model_request():
    async with Store.open(":memory:") as store:
        await approved(store, "a")
        provider = SearchProvider()
        bot = Bot(Settings(_env_file=None), store, provider)
        reply = await bot.chat("a", "你好")
        assert reply
        assert len(provider.calls) == 1
        assert not provider.calls[0][1].get("tools")


async def test_bot_search_turn_caps_total_requests_and_keeps_final_reply():
    async with Store.open(":memory:") as store:
        await approved(store, "a")
        provider = SearchProvider()
        bot = Bot(
            Settings(
                _env_file=None,
                agent_web_enabled=True,
                agent_disabled_tools={"read_url"},
            ),
            store,
            provider,
        )
        reply = await bot.chat("a", "DeepSeek 最新联网功能，比较并计算", explicit_search=True)
        assert reply
        assert len(provider.calls) == 4
        assert provider.calls[0][1]["tools"][0]["type"] == "deepseek_web_search"
        assert provider.calls[-1][1].get("tools") is None


async def test_bot_total_two_spends_one_planning_call_and_keeps_the_final_reply(tmp_path):
    async with Store.open(":memory:") as store:
        await approved(store, "a")
        provider = SearchProvider()
        bot = Bot(
            Settings(
                _env_file=None,
                agent_web_enabled=True,
                agent_disabled_tools={"read_url"},
                agent_turn_total_requests=2,
                agent_turn_final_reserved_requests=1,
            ),
            store,
            provider,
        )
        reply = await bot.chat("a", "DeepSeek 最新联网功能，比较并计算", explicit_search=True)
        assert reply and reply != LIMIT_ERROR
        assert len(provider.calls) == 2
        assert provider.calls[0][1]["tools"][0]["type"] == "deepseek_web_search"
        assert provider.calls[1][1].get("tools") is None


async def test_bot_final_reply_uses_existing_error_path_when_daily_budget_is_exhausted():
    async with Store.open(":memory:") as store:
        await approved(store, "a")
        provider = SearchProvider()
        bot = Bot(
            Settings(
                _env_file=None,
                agent_web_enabled=True,
                agent_disabled_tools={"read_url"},
                user_daily_requests=3,
            ),
            store,
            provider,
        )
        reply = await bot.chat("a", "DeepSeek 最新联网功能，比较并计算", explicit_search=True)
        assert reply == LIMIT_ERROR
        # Native search plus both planning calls fit; the final reply is denied daily.
        assert len(provider.calls) == 3
        assert (await store.usage("a"))[0] == 3


def test_turn_settings_defaults_and_bounds():
    from pydantic import ValidationError

    settings = Settings(_env_file=None)
    assert settings.agent_turn_total_requests == 4
    assert settings.agent_turn_final_reserved_requests == 1
    # Existing daily and per-engine amounts are unchanged by S208.
    assert settings.conversation_turn_requests == 2
    assert settings.conversation_turn_tokens == 80_000
    assert settings.conversation_turn_cost_micros == 50_000
    assert settings.agent_model_loops == 2
    with pytest.raises(ValidationError):
        Settings(
            _env_file=None,
            agent_turn_total_requests=1,
            agent_turn_final_reserved_requests=2,
        )
