"""Reply generation contract. Dispatch, authorization, sending and state belong to Core."""

import asyncio
import logging
from collections import Counter, defaultdict
from collections.abc import Awaitable, Callable, Mapping
from dataclasses import dataclass, replace
from time import monotonic
from typing import Protocol

from openai.types.chat import ChatCompletionMessageParam
from pydantic import BaseModel, ConfigDict, Field

from .budget import (
    BudgetExceeded,
    ModelBudget,
    TurnExecutionBudget,
    model_input_bound,
)
from .conversation_budget import PromptUse
from .conversation_context import ConversationContext, TurnLimits
from .model import Completion, ModelUnavailable
from .persona.dialogue import Interaction, generate
from .persona.director import IntentProposal, StoryProposal
from .persona.narrative import Note
from .persona.plot import Belief

log = logging.getLogger(__name__)


@dataclass(frozen=True)
class GenerationRequest:
    user: str
    persona: str
    version: int
    turn_id: str
    text: str
    events: frozenset[str]
    make_prompt: Callable[[bool], list[ChatCompletionMessageParam]]
    max_tokens: int
    model_options: Mapping
    narrative: bool
    plot: bool
    director: bool
    purpose: str
    context: ConversationContext | None = None
    limits: TurnLimits = TurnLimits()
    cancel: asyncio.Event | None = None
    authorized: Callable[[], Awaitable[bool]] | None = None
    engine: str | None = None


@dataclass(frozen=True)
class GenerationResult:
    completion: Completion
    interaction: Interaction | Note | None = None
    belief: Belief | None = None
    intent: IntentProposal | None = None
    story: StoryProposal | None = None
    context_used: PromptUse | None = None
    engine: str = "unknown"
    engine_version: str = "unknown"


class EngineProfile(BaseModel):
    model_config = ConfigDict(extra="forbid", frozen=True)
    engine: str = Field("legacy", pattern=r"^[a-z][a-z0-9_-]{0,47}$")
    pilot_only: bool = False
    temperature: float | None = Field(None, ge=0, le=2)
    top_p: float | None = Field(None, gt=0, le=1)
    max_tokens: int | None = Field(None, ge=32, le=8000)
    prompt: str = Field("", max_length=800)
    world_info: bool = True
    dynamic_examples: bool = True


class TurnBudget:
    """Give an engine only the authorized user's budget, with a fixed request limit."""

    def __init__(
        self,
        budget: ModelBudget,
        request: GenerationRequest,
        execution: TurnExecutionBudget | None = None,
    ):
        self._budget = budget
        self._snapshot = budget.snapshot()
        self._request = request
        self.execution = execution
        self._execution = execution
        self.requests = self.tokens = self.cost = 0

    async def complete(self, user, messages, *, max_tokens, purpose="chat", **options):
        scope = self._request
        if user != scope.user or purpose != scope.purpose or not 0 < max_tokens <= scope.max_tokens:
            raise ValueError("Conversation engine exceeded its request scope")
        if (scope.cancel and scope.cancel.is_set()) or (
            scope.authorized and not await scope.authorized()
        ):
            if scope.cancel:
                scope.cancel.set()
            raise asyncio.CancelledError
        input_tokens = model_input_bound(messages, options, options.get("input_reserve", 0))
        output_bound = self._snapshot.output_bound(max_tokens)
        tokens = input_tokens + output_bound
        cost = self._snapshot.rates.cost(input_tokens, output_bound)
        limits = scope.limits
        if (
            self.requests >= limits.requests
            or self.tokens + tokens > limits.tokens
            or self.cost + cost > limits.cost_micros
        ):
            raise BudgetExceeded()
        # Reserve before yielding to the provider, including failed attempts.
        self.requests += 1
        self.tokens += tokens
        self.cost += cost
        return await self._budget.complete(
            user,
            messages,
            max_tokens=max_tokens,
            purpose=purpose,
            snapshot=self._snapshot,
            turn=self._execution,
            **options,
        )


class ConversationEngine(Protocol):
    async def generate(self, request: GenerationRequest, budget: TurnBudget) -> GenerationResult:
        """Generate through the supplied budget. Return content and proposed state."""

    async def close(self) -> None: ...


class LegacyEngine:
    engine_version = "bigfatfish-legacy-v1"

    async def generate(self, request: GenerationRequest, budget: TurnBudget) -> GenerationResult:
        used = None
        compose = request.make_prompt
        if request.context and request.context.persona.skill:
            from .sillytavern import skill_legacy

            def compose(structured):
                nonlocal used
                messages, used = skill_legacy(request, structured)
                return messages

        reply = GenerationResult(
            *await generate(
                budget,
                request.user,
                request.text,
                request.events,
                compose,
                max_tokens=request.max_tokens,
                model_options=dict(request.model_options),
                narrative=request.narrative,
                plot=request.plot,
                director=request.director,
                purpose=request.purpose,
            )
        )
        return replace(reply, context_used=used)

    async def close(self) -> None:
        pass


EngineFactory = Callable[[str, int], ConversationEngine]


class EngineManager:
    def __init__(
        self,
        configured: Mapping[str, str],
        *,
        factories: Mapping[str, EngineFactory] | None = None,
        timeout: float | None = None,
        idle_seconds: float = 600,
        shutdown: Callable[[], Awaitable[None]] | None = None,
        native_status: Callable[[], dict] | None = None,
        probe: Callable[[], Awaitable[None]] | None = None,
    ):
        self.configured = dict(configured)
        self.factories: dict[str, EngineFactory] = dict(factories or {})
        self.factories["legacy"] = lambda _persona, _version: LegacyEngine()
        self.runtime_overrides: dict[str, str] = {}
        self.instances: dict[tuple[str, str, int], ConversationEngine] = {}
        self.timeout = timeout
        self.idle_seconds = idle_seconds
        self.shutdown = shutdown
        self.native_status = native_status
        self.probe = probe
        self.closed = False
        self.active = Counter()
        self.last_used = {}
        self.inflight = set()
        self.errors = defaultdict(Counter)
        self.versions = {}
        self.profiles: dict[str, EngineProfile] = {}

    def selection(self, persona: str, *, pilot: bool = False) -> dict:
        profile = self.profiles.get(persona)
        requested = (
            profile.engine
            if profile
            else self.runtime_overrides.get(persona, self.configured.get(persona, "legacy"))
        )
        permitted = not profile or not profile.pilot_only or pilot
        status = self.native_status() if requested == "sillytavern" and self.native_status else None
        effective = (
            requested
            if requested in self.factories and permitted and (not status or status["usable"])
            else "legacy"
        )
        return {
            "requested": requested,
            "effective": effective,
            "health": status,
            "version": self.versions.get(persona) if permitted else None,
            "profile": profile.model_dump() if profile else None,
            "errors": dict(self.errors.get(persona, {})),
            "available": sorted(self.factories),
            "overridden": bool(profile) or persona in self.runtime_overrides,
        }

    def select(self, persona: str, engine: str) -> None:
        if engine not in self.factories:
            raise ValueError("Engine is not registered")
        self.runtime_overrides[persona] = engine

    async def generate(
        self,
        request: GenerationRequest,
        budget: ModelBudget,
        *,
        cancel: asyncio.Event | None = None,
        pilot: bool = False,
        execution: TurnExecutionBudget | None = None,
    ) -> GenerationResult:
        cancel = cancel or request.cancel
        if self.closed or (cancel and cancel.is_set()):
            raise asyncio.CancelledError
        await self.reap()
        if self.closed or (cancel and cancel.is_set()):
            raise asyncio.CancelledError
        engine = request.engine or self.selection(request.persona, pilot=pilot)["effective"]
        key = (engine, request.persona, request.version)
        instance = self.instances.get(key)
        if instance is None:
            instance = self.factories[engine](request.persona, request.version)
            self.instances[key] = instance
        active_task = asyncio.current_task()
        self.inflight.add(active_task)
        self.active[key] += 1
        try:
            async with asyncio.timeout(self.timeout):
                result = await self._wait(instance, request, budget, cancel, execution)
        except TimeoutError:
            self.errors[request.persona]["timeout"] += 1
            raise ModelUnavailable("Conversation engine timed out") from None
        except (OSError, ModelUnavailable) as exc:
            self.errors[request.persona]["unavailable"] += 1
            if engine == "legacy" or isinstance(exc, ModelUnavailable):
                raise
            raise ModelUnavailable("Conversation engine unavailable") from None
        finally:
            self.active[key] -= 1
            self.last_used[key] = monotonic()
            self.inflight.discard(active_task)
        self.versions[request.persona] = {
            "engine": engine,
            "persona": request.version,
            "runtime": getattr(instance, "engine_version", "builtin"),
            "model": result.completion.model_version or budget.model.name,
            "skill": request.context.persona.skill if request.context else "",
        }
        log.info(
            "conversation_generation_completed",
            extra={
                "engine": engine,
                "persona_id": request.persona,
                "persona_version": request.version,
            },
        )
        return replace(
            result, engine=engine, engine_version=self.versions[request.persona]["runtime"]
        )

    @staticmethod
    async def _wait(instance, request, budget, cancel, execution=None):
        bounded = TurnBudget(budget, request, execution)
        if cancel is None:
            return await instance.generate(request, bounded)
        generation = asyncio.create_task(instance.generate(request, bounded))
        signal = asyncio.create_task(cancel.wait())
        try:
            done, _ = await asyncio.wait((generation, signal), return_when=asyncio.FIRST_COMPLETED)
            if signal in done:
                raise asyncio.CancelledError
            return generation.result()
        finally:
            for task in (generation, signal):
                if not task.done():
                    task.cancel()
            await asyncio.gather(generation, signal, return_exceptions=True)

    async def maintain(self) -> None:
        if self.probe:
            await self.probe()
        await self.reap()

    async def reap(self) -> None:
        now = monotonic()
        expired = [
            key
            for key, last in self.last_used.items()
            if not self.active[key] and now - last >= self.idle_seconds
        ]
        engines = []
        for key in expired:
            engines.append(self.instances.pop(key))
            self.last_used.pop(key)
            self.active.pop(key)
        await asyncio.gather(*(engine.close() for engine in engines), return_exceptions=True)

    async def close(self) -> None:
        if self.closed:
            return
        self.closed = True
        pending = self.inflight - {asyncio.current_task()}
        for task in pending:
            task.cancel()
        await asyncio.gather(*pending, return_exceptions=True)
        instances, self.instances = self.instances, {}
        await asyncio.gather(
            *(engine.close() for engine in instances.values()), return_exceptions=True
        )
        if self.shutdown:
            await self.shutdown()
