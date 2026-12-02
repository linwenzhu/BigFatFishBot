import asyncio
import logging
from collections import deque
from contextvars import ContextVar
from datetime import datetime, timedelta, timezone
from time import perf_counter
from uuid import uuid4

from openai.types.chat import ChatCompletionMessageParam

from .model import ChatModel, Completion, EmptyCompletion
from .settings import Settings
from .store import Store

log = logging.getLogger(__name__)

BUSINESS_TZ = timezone(timedelta(hours=8))
PRICE_UNIT = 1_000_000
usage_persona: ContextVar[str] = ContextVar("usage_persona", default="unattributed")


class BudgetExceeded(Exception):
    pass


class GlobalModelBudget:
    """Serialize admission across process-owned channel stores without copying user data."""

    def __init__(self, stores: tuple[Store, ...], limits: tuple[int, int, int]) -> None:
        self.stores = stores
        self.limits = limits
        self.lock = asyncio.Lock()

    async def reserve(self, store: Store, *args, meter=None) -> bool:
        day, _, tokens, cost, *_ = args
        async with self.lock:
            rows = [await item.model_budget_totals(day) for item in self.stores]
            if any(
                limit and sum(used) + amount > limit
                for limit, used, amount in zip(
                    self.limits, zip(*rows, strict=True), (1, tokens, cost), strict=True
                )
            ):
                return False
            return await store.reserve_model(*args, meter=meter)


def conservative_input(messages: list[ChatCompletionMessageParam]) -> int:
    return 96 + sum(len(str(message.get("content", "")).encode()) + 24 for message in messages)


def model_input_bound(messages, options, input_reserve=0):
    wire_bytes = len(str(options.get("tools", "")).encode()) + sum(
        len(str(message.get("tool_calls", "")).encode()) for message in messages
    )
    return max(input_reserve, conservative_input(messages) + wire_bytes)


class ModelBudget:
    def __init__(self, store: Store, model: ChatModel, settings: Settings) -> None:
        self.store = store
        self.model = model
        self.settings = settings
        self.latencies_ms: deque[int] = deque(maxlen=512)
        self.global_budget: GlobalModelBudget | None = None

    def estimate_cost(self, input_tokens: int, output_tokens: int) -> int:
        numerator = (
            self.settings.input_price_micros_per_million * input_tokens
            + self.settings.output_price_micros_per_million * output_tokens
        )
        return (numerator + PRICE_UNIT - 1) // PRICE_UNIT

    async def complete(
        self,
        user: str,
        messages: list[ChatCompletionMessageParam],
        *,
        max_tokens: int,
        purpose: str = "chat",
        input_reserve: int = 0,
        **options,
    ) -> Completion:
        date = datetime.now(BUSINESS_TZ).date()
        day = date.isoformat()
        input_bound = model_input_bound(messages, options, input_reserve)
        tokens = input_bound + max_tokens
        cost = self.estimate_cost(input_bound, max_tokens)
        meter = (uuid4().hex, usage_persona.get()) if self.global_budget else None
        reservation = (
            day,
            user,
            tokens,
            cost,
            (
                self.settings.global_daily_requests,
                self.settings.global_daily_tokens,
                self.settings.global_daily_cost_micros,
            ),
            (self.settings.user_daily_requests, self.settings.user_daily_tokens),
            (date - timedelta(days=14)).isoformat(),
        )
        accepted = (
            await self.global_budget.reserve(self.store, *reservation, meter=meter)
            if self.global_budget
            else await self.store.reserve_model(*reservation)
        )
        if not accepted:
            log.info("model_budget_denied", extra={"purpose": purpose})
            raise BudgetExceeded()
        # A failed or cancelled request may already have cost money. Keep its reservation.
        start = perf_counter()
        try:
            result = await self.model.complete(messages, max_tokens=max_tokens, **options)
        except BaseException as error:
            log.warning(
                "model_request_failed",
                extra={
                    "purpose": purpose,
                    "elapsed_ms": round((perf_counter() - start) * 1_000),
                    "error_type": type(error).__name__,
                },
            )
            if isinstance(error, EmptyCompletion) and error.prompt_tokens > 0:
                await self.store.settle_model(
                    day,
                    user,
                    error.prompt_tokens + error.completion_tokens - tokens,
                    self.estimate_cost(error.prompt_tokens, error.completion_tokens) - cost,
                    **(
                        {
                            "meter": (
                                meter[0],
                                error.prompt_tokens,
                                error.completion_tokens,
                                self.estimate_cost(error.prompt_tokens, error.completion_tokens),
                            )
                        }
                        if meter
                        else {}
                    ),
                )
            raise
        elapsed = round((perf_counter() - start) * 1_000)
        self.latencies_ms.append(elapsed)
        log.info(
            "model_request",
            extra={
                "purpose": purpose,
                "elapsed_ms": elapsed,
                "input_tokens": result.prompt_tokens,
                "output_tokens": result.completion_tokens,
            },
        )
        if result.prompt_tokens > 0:
            actual_tokens = result.prompt_tokens + result.completion_tokens
            actual_cost = self.estimate_cost(result.prompt_tokens, result.completion_tokens)
            if meter:
                await self.store.settle_model(
                    day,
                    user,
                    actual_tokens - tokens,
                    actual_cost - cost,
                    meter=(meter[0], result.prompt_tokens, result.completion_tokens, actual_cost),
                )
            else:
                await self.store.settle_model(day, user, actual_tokens - tokens, actual_cost - cost)
        return result
