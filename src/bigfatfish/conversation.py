"""Reply generation contract. Dispatch, authorization, sending and state belong to Core."""

import asyncio
import logging
from collections.abc import Callable, Mapping
from dataclasses import dataclass
from typing import Protocol

from openai.types.chat import ChatCompletionMessageParam

from .budget import ModelBudget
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


@dataclass(frozen=True)
class GenerationResult:
    completion: Completion
    interaction: Interaction | Note | None = None
    belief: Belief | None = None
    intent: IntentProposal | None = None
    story: StoryProposal | None = None


class TurnBudget:
    """Give an engine only the authorized user's budget, with a fixed request limit."""

    def __init__(self, budget: ModelBudget, request: GenerationRequest):
        self._budget = budget
        self._request = request

    async def complete(self, user, messages, *, max_tokens, purpose="chat", **options):
        scope = self._request
        if user != scope.user or purpose != scope.purpose or not 0 < max_tokens <= scope.max_tokens:
            raise ValueError("Conversation engine exceeded its request scope")
        return await self._budget.complete(
            user, messages, max_tokens=max_tokens, purpose=purpose, **options
        )


class ConversationEngine(Protocol):
    async def generate(self, request: GenerationRequest, budget: TurnBudget) -> GenerationResult:
        """Generate through the supplied budget. Return content and proposed state."""

    async def close(self) -> None: ...


class LegacyEngine:
    async def generate(self, request: GenerationRequest, budget: TurnBudget) -> GenerationResult:
        return GenerationResult(
            *await generate(
                budget,
                request.user,
                request.text,
                request.events,
                request.make_prompt,
                max_tokens=request.max_tokens,
                model_options=dict(request.model_options),
                narrative=request.narrative,
                plot=request.plot,
                director=request.director,
                purpose=request.purpose,
            )
        )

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
    ):
        self.configured = dict(configured)
        self.factories: dict[str, EngineFactory] = dict(factories or {})
        self.factories["legacy"] = lambda _persona, _version: LegacyEngine()
        self.runtime_overrides: dict[str, str] = {}
        self.instances: dict[tuple[str, str, int], ConversationEngine] = {}
        self.timeout = timeout

    def selection(self, persona: str) -> dict:
        requested = self.runtime_overrides.get(persona, self.configured.get(persona, "legacy"))
        return {
            "requested": requested,
            "effective": requested if requested in self.factories else "legacy",
            "available": sorted(self.factories),
            "overridden": persona in self.runtime_overrides,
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
    ) -> GenerationResult:
        if cancel is not None and cancel.is_set():
            raise asyncio.CancelledError
        engine = self.selection(request.persona)["effective"]
        key = (engine, request.persona, request.version)
        instance = self.instances.get(key)
        if instance is None:
            instance = self.factories[engine](request.persona, request.version)
            self.instances[key] = instance
        try:
            async with asyncio.timeout(self.timeout):
                result = await self._wait(instance, request, budget, cancel)
        except TimeoutError:
            raise ModelUnavailable("Conversation engine timed out") from None
        except OSError:
            if engine == "legacy":
                raise
            raise ModelUnavailable("Conversation engine unavailable") from None
        log.info(
            "conversation_generation_completed",
            extra={
                "engine": engine,
                "persona_id": request.persona,
                "persona_version": request.version,
            },
        )
        return result

    @staticmethod
    async def _wait(instance, request, budget, cancel):
        bounded = TurnBudget(budget, request)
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

    async def close(self) -> None:
        instances, self.instances = self.instances, {}
        await asyncio.gather(*(engine.close() for engine in instances.values()))
