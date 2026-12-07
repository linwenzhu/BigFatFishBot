import asyncio
import logging
from collections import deque
from contextvars import ContextVar
from dataclasses import dataclass, field, replace
from datetime import datetime, timedelta, timezone
from time import monotonic, perf_counter
from uuid import uuid4

from openai.types.chat import ChatCompletionMessageParam

from .model import ChatModel, Completion, EmptyCompletion, ModelRates, ModelUnavailable
from .providers.transport import active_model_attempt
from .settings import Settings
from .store import Store

log = logging.getLogger(__name__)

BUSINESS_TZ = timezone(timedelta(hours=8))
usage_persona: ContextVar[str] = ContextVar("usage_persona", default="unattributed")


class BudgetExceeded(Exception):
    pass


# The conversation engine's own answer consumes the reserved final-reply slot.
FINAL_REPLY_PURPOSES = frozenset({"chat", "final_reply"})


@dataclass(frozen=True)
class TurnReservation:
    tokens: int
    cost_micros: int
    final_reply: bool
    identifier: str = field(default_factory=lambda: uuid4().hex)


@dataclass
class TurnExecutionBudget:
    """One merged Bot turn shared by planning, tools and the final reply.

    Reservations happen synchronously before a provider call, so a failed or
    cancelled attempt keeps both its request and its token/cost reservation.
    ``final_reply_reserved_requests`` protects the answer from planning loops.
    """

    turn_id: str
    request_limit: int
    token_limit: int
    cost_limit_micros: int
    final_reply_reserved_requests: int = 1
    deadline: float | None = None
    request_attempts: int = 0
    actual_path: str | None = None
    pi_requested: bool = False
    pi_started: bool = False
    pi_outcome: str | None = None
    fallback_reason: str | None = None
    provider_calls: int = 0
    http_posts: int = 0
    egress_reserved_micros: int = 0
    known_cost_micros: int = 0
    reserved_tokens: int = 0
    reserved_cost_micros: int = 0
    per_purpose: dict[str, int] = field(default_factory=dict)
    final_reply_hold_tokens: int = 0
    final_reply_hold_cost_micros: int = 0
    final_reply_hold: bool = False
    final_reply_hold_consumed: bool = False
    planning_disabled: bool = False
    settled_attempts: set[str] = field(default_factory=set, init=False, repr=False)

    def __post_init__(self):
        if min(self.request_limit, self.token_limit, self.cost_limit_micros) < 0:
            raise ValueError("turn budget limits cannot be negative")
        self.final_reply_reserved_requests = max(
            0, min(self.final_reply_reserved_requests, self.request_limit)
        )

    @property
    def remaining_requests(self) -> int:
        return max(0, self.request_limit - self.request_attempts)

    @property
    def purpose_counts(self) -> dict[str, int]:
        return self.per_purpose

    def planning_closed(self) -> bool:
        return self.planning_disabled or (self.deadline is not None and monotonic() > self.deadline)

    def skip_planning(self) -> None:
        """Use evidence already gathered instead of starting another planning call."""
        self.planning_disabled = True

    def hold_final_reply(self, tokens: int, cost_micros: int) -> bool:
        """Reserve the answer before planning can spend its request or budget."""
        tokens = max(0, tokens)
        cost_micros = max(0, cost_micros)
        if self.final_reply_hold or self.final_reply_hold_consumed:
            return True
        if self.final_reply_reserved_requests < 1:
            # Planning may use every request; the operator disabled the reserve.
            return True
        if self.request_attempts + 1 > self.request_limit:
            return False
        if self.reserved_tokens + tokens > self.token_limit:
            return False
        if self.reserved_cost_micros + cost_micros > self.cost_limit_micros:
            return False
        self.final_reply_hold = True
        self.final_reply_hold_tokens = tokens
        self.final_reply_hold_cost_micros = cost_micros
        self.reserved_tokens += tokens
        self.reserved_cost_micros += cost_micros
        return True

    def reserve(self, purpose: str, tokens: int, cost_micros: int) -> TurnReservation:
        """Count an attempt and reserve its worst case before the provider call."""
        final_reply = purpose in FINAL_REPLY_PURPOSES
        if not final_reply and self.planning_closed():
            raise BudgetExceeded("turn_planning_closed")
        use_hold = final_reply and self.final_reply_hold and not self.final_reply_hold_consumed
        # When the answer consumes its hold, replace the estimate with this request.
        base_tokens = self.reserved_tokens - (self.final_reply_hold_tokens if use_hold else 0)
        base_cost = self.reserved_cost_micros - (
            self.final_reply_hold_cost_micros if use_hold else 0
        )
        reserved_slots = 0 if self.final_reply_hold_consumed else self.final_reply_reserved_requests
        if final_reply:
            allowed = self.request_attempts + 1 <= self.request_limit
        else:
            allowed = self.request_attempts + 1 + reserved_slots <= self.request_limit
        if not allowed:
            raise BudgetExceeded("turn_request_limit")
        if base_tokens + tokens > self.token_limit:
            raise BudgetExceeded("turn_token_limit")
        if base_cost + cost_micros > self.cost_limit_micros:
            raise BudgetExceeded("turn_cost_limit")
        self.request_attempts += 1
        self.reserved_tokens = base_tokens + tokens
        self.reserved_cost_micros = base_cost + cost_micros
        if use_hold:
            self.final_reply_hold_consumed = True
        self.per_purpose[purpose] = self.per_purpose.get(purpose, 0) + 1
        return TurnReservation(tokens, cost_micros, final_reply)

    def settle(self, reservation: TurnReservation, tokens: int, cost_micros: int) -> None:
        """Replace a successful reservation with the provider-reported actuals."""
        if reservation.identifier in self.settled_attempts:
            return
        self.settled_attempts.add(reservation.identifier)
        self.reserved_tokens = max(0, self.reserved_tokens - reservation.tokens + max(0, tokens))
        self.reserved_cost_micros = max(
            0, self.reserved_cost_micros - reservation.cost_micros + max(0, cost_micros)
        )


class GlobalModelBudget:
    """Serialize admission across process-owned channel stores without copying user data."""

    def __init__(self, stores: tuple[Store, ...], limits: tuple[int, int, int]) -> None:
        self.stores = stores
        self.limits = limits
        self.lock = asyncio.Lock()

    async def reserve(self, store: Store, *args, meter=None) -> bool:
        day, _, tokens, cost, *_ = args
        async with self.lock:
            for item in self.stores:
                if await item.model_budget_frozen(day):
                    return False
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
    wire_bytes = sum(
        len(str(options.get(key, "")).encode()) for key in ("tools", "json_schema")
    ) + sum(
        len(str(message.get(field, "")).encode())
        for message in messages
        for field in ("tool_calls", "reasoning_content", "tool_call_id", "name")
    )
    return max(input_reserve, conservative_input(messages) + wire_bytes)


@dataclass(frozen=True)
class ModelSnapshot:
    model: ChatModel
    rates: ModelRates

    def output_bound(self, max_tokens):
        bound = getattr(self.model, "output_bound", None)
        return bound(max_tokens) if bound else max_tokens

    def measured_cost(self, result):
        return self.rates.cost(
            result.prompt_tokens,
            result.completion_tokens,
            cached=result.cached_input_tokens,
            write=result.cache_write_tokens,
        )


class ModelBudget:
    def __init__(self, store: Store, model: ChatModel, settings: Settings) -> None:
        self.store = store
        self.model = model
        self.settings = settings
        self.latencies_ms: deque[int] = deque(maxlen=512)
        self.global_budget: GlobalModelBudget | None = None

    def snapshot(self, model=None):
        model = self.model if model is None else model
        return ModelSnapshot(
            model,
            getattr(model, "rates", None)
            or ModelRates(
                self.settings.input_price_micros_per_million,
                self.settings.output_price_micros_per_million,
            ),
        )

    @property
    def rates(self):
        return self.snapshot().rates

    def estimate_cost(self, input_tokens: int, output_tokens: int) -> int:
        return self.rates.cost(input_tokens, output_tokens)

    def output_bound(self, max_tokens):
        return self.snapshot().output_bound(max_tokens)

    async def complete(
        self,
        user: str,
        messages: list[ChatCompletionMessageParam],
        *,
        max_tokens: int,
        purpose: str = "chat",
        input_reserve: int = 0,
        snapshot: ModelSnapshot | None = None,
        turn: TurnExecutionBudget | None = None,
        **options,
    ) -> Completion:
        snapshot = snapshot or self.snapshot()
        model = snapshot.model
        date = datetime.now(BUSINESS_TZ).date()
        day = date.isoformat()
        input_bound = model_input_bound(messages, options, input_reserve)
        output_bound = snapshot.output_bound(max_tokens)
        capabilities = getattr(model, "capabilities", None)
        if capabilities:
            capabilities.validate_request(options, output=output_bound, input_tokens=input_bound)
        monetary_limit = self.settings.global_daily_cost_micros or (
            self.global_budget and self.global_budget.limits[2]
        )
        if getattr(model, "requires_cost_limit", False) and not (
            self.settings.global_daily_cost_micros
            and (self.global_budget is None or self.global_budget.limits[2])
        ):
            raise ModelUnavailable("model_cost_limit_unavailable")
        if monetary_limit and not (snapshot.rates.input > 0 and snapshot.rates.output > 0):
            raise ModelUnavailable("model_rates_unavailable")
        tokens = input_bound + output_bound
        cost = snapshot.rates.cost(input_bound, output_bound)
        # The shared turn budget reserves before the daily ledgers and the provider.
        turn_reservation = turn.reserve(purpose, tokens, cost) if turn is not None else None
        attempt = turn_reservation.identifier if turn_reservation else uuid4().hex
        meter = (
            attempt,
            usage_persona.get(),
            getattr(model, "provider", "unknown"),
            model.name,
            getattr(model, "profile_id", getattr(model, "provider", "unknown")),
            purpose,
            "USD",
        )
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
            else await self.store.reserve_model(*reservation, meter=meter)
        )
        if not accepted:
            log.info("model_budget_denied", extra={"purpose": purpose})
            raise BudgetExceeded()
        if not await self.store.model_attempt_state(attempt, "reserved", "egress_started"):
            raise ModelUnavailable("model_attempt_unavailable")
        if turn is not None:
            turn.provider_calls += 1
            turn.egress_reserved_micros += cost
        start = perf_counter()
        error = None
        context = active_model_attempt.set(turn)
        try:
            result = await model.complete(messages, max_tokens=max_tokens, **options)
        except EmptyCompletion as exc:
            result, error = exc, exc
        except BaseException as exc:
            definite = isinstance(exc, ModelUnavailable) and str(exc) in {
                "provider_rejected",
                "rate_limited",
            }
            await self.store.model_attempt_state(
                attempt,
                "egress_started",
                "failed" if definite else "unknown",
                "provider_rejected" if definite else "request_outcome_unknown",
            )
            log.warning(
                "model_request_failed",
                extra={
                    "attempt_id": attempt,
                    "purpose": purpose,
                    "elapsed_ms": round((perf_counter() - start) * 1_000),
                    "error_type": "provider_rejected" if definite else "request_outcome_unknown",
                },
            )
            raise
        finally:
            active_model_attempt.reset(context)
        elapsed = round((perf_counter() - start) * 1_000)
        self.latencies_ms.append(elapsed)
        actual_cost = cost
        if trusted_usage(result):
            actual_tokens = result.prompt_tokens + result.completion_tokens
            actual_cost = snapshot.measured_cost(result)
            overrun = (
                result.prompt_tokens > input_bound
                or result.completion_tokens > output_bound
                or actual_cost > cost
            )
            settled = await self.store.settle_model(
                day,
                user,
                actual_tokens - tokens,
                actual_cost - cost,
                meter=(
                    attempt,
                    result.prompt_tokens,
                    result.completion_tokens,
                    actual_cost,
                    getattr(result, "model_version", None),
                    result.cached_input_tokens,
                    result.cache_write_tokens,
                    result.reasoning_tokens,
                ),
                overrun=overrun,
            )
            if settled and turn is not None:
                turn.known_cost_micros += actual_cost
            if not settled or overrun:
                code = "model_usage_overrun" if overrun else "model_attempt_already_settled"
                log.warning(code, extra={"attempt_id": attempt, "purpose": purpose})
                raise ModelUnavailable(code)
            if turn is not None and turn_reservation is not None:
                turn.settle(turn_reservation, actual_tokens, actual_cost)
        else:
            await self.store.model_attempt_state(
                attempt, "egress_started", "unknown", "unverified_usage"
            )
            log.warning("model_usage_unverified", extra={"attempt_id": attempt, "purpose": purpose})
        log.info(
            "model_request",
            extra={"attempt_id": attempt, "purpose": purpose, "elapsed_ms": elapsed},
        )
        if error:
            error.estimated_micros = actual_cost
            raise error
        return replace(result, estimated_micros=actual_cost)


def trusted_usage(result):
    prompt, output = result.prompt_tokens, result.completion_tokens
    cached, written, reasoning = (
        result.cached_input_tokens,
        result.cache_write_tokens,
        result.reasoning_tokens,
    )
    return (
        type(prompt) is int
        and prompt > 0
        and type(output) is int
        and output >= 0
        and all(
            value is None or (type(value) is int and value >= 0)
            for value in (cached, written, reasoning)
        )
        and (cached or 0) + (written or 0) <= prompt
        and (reasoning or 0) <= output
    )
