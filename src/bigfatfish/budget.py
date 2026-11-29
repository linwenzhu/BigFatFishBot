from datetime import datetime, timedelta, timezone

from openai.types.chat import ChatCompletionMessageParam

from .model import ChatModel, Completion, EmptyCompletion
from .settings import Settings
from .store import Store

BUSINESS_TZ = timezone(timedelta(hours=8))
PRICE_UNIT = 1_000_000


class BudgetExceeded(Exception):
    pass


def conservative_input(messages: list[ChatCompletionMessageParam]) -> int:
    return 96 + sum(len(str(message.get("content", "")).encode()) + 24 for message in messages)


class ModelBudget:
    def __init__(self, store: Store, model: ChatModel, settings: Settings) -> None:
        self.store = store
        self.model = model
        self.settings = settings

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
        **options,
    ) -> Completion:
        date = datetime.now(BUSINESS_TZ).date()
        day = date.isoformat()
        input_bound = conservative_input(messages)
        tokens = input_bound + max_tokens
        cost = self.estimate_cost(input_bound, max_tokens)
        if not await self.store.reserve_model(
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
        ):
            raise BudgetExceeded()
        # A failed or cancelled request may already have cost money. Keep its reservation.
        try:
            result = await self.model.complete(messages, max_tokens=max_tokens, **options)
        except EmptyCompletion as error:
            if error.prompt_tokens > 0:
                await self.store.settle_model(
                    day,
                    user,
                    error.prompt_tokens + error.completion_tokens - tokens,
                    self.estimate_cost(error.prompt_tokens, error.completion_tokens) - cost,
                )
            raise
        if result.prompt_tokens > 0:
            actual_tokens = result.prompt_tokens + result.completion_tokens
            actual_cost = self.estimate_cost(result.prompt_tokens, result.completion_tokens)
            await self.store.settle_model(day, user, actual_tokens - tokens, actual_cost - cost)
        return result
