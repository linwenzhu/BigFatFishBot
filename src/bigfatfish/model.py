import re
from dataclasses import dataclass, field
from typing import Protocol

from openai.types.chat import ChatCompletionMessageParam

PRICE_UNIT = 1_000_000
MODEL_ID = re.compile(r"[a-zA-Z0-9._:/-]{1,96}")


@dataclass(frozen=True)
class ModelRates:
    input: int
    output: int
    cached: int | None = None
    write: int | None = None

    def cost(self, prompt, completion, *, cached=None, write=None):
        # Without cache attribution, price each plausible unknown input token at its highest rate.
        remaining = prompt
        numerator = completion * self.output
        if cached is not None and 0 <= cached <= remaining:
            numerator += cached * (self.cached if self.cached is not None else self.input)
            remaining -= cached
        if write is not None and 0 <= write <= remaining:
            numerator += write * (self.write if self.write is not None else self.input)
            remaining -= write
            numerator += remaining * (
                self.input if cached is not None else max(self.input, self.cached or 0)
            )
        else:
            numerator += remaining * max(self.input, self.write or 0, self.cached or 0)
        return (numerator + PRICE_UNIT - 1) // PRICE_UNIT


@dataclass(frozen=True)
class ToolCall:
    id: str
    name: str
    arguments: str


@dataclass(frozen=True)
class Completion:
    text: str
    prompt_tokens: int = 0
    completion_tokens: int = 0
    tool_calls: tuple[ToolCall, ...] = ()
    provider_web_steps: tuple[dict, ...] = ()
    cached_input_tokens: int | None = None
    model_version: str | None = None
    cache_write_tokens: int | None = None
    reasoning_tokens: int | None = None
    finish_reason: str | None = None
    estimated_micros: int | None = None
    # A single in-flight tool loop may replay the provider's assistant message. Never serialize it.
    tool_reasoning: str | None = field(default=None, repr=False, compare=False)


class ModelUnavailable(Exception):
    pass


class ModelCapabilityError(ModelUnavailable):
    pass


class ModelTimeout(ModelUnavailable):
    pass


class ModelRateLimited(ModelUnavailable):
    pass


class EmptyCompletion(ModelUnavailable):
    def __init__(
        self,
        reason: str,
        prompt_tokens: int = 0,
        completion_tokens: int = 0,
        *,
        cached_input_tokens: int | None = None,
        cache_write_tokens: int | None = None,
        reasoning_tokens: int | None = None,
    ) -> None:
        super().__init__(reason)
        self.prompt_tokens = prompt_tokens
        self.completion_tokens = completion_tokens
        self.cached_input_tokens = cached_input_tokens
        self.cache_write_tokens = cache_write_tokens
        self.reasoning_tokens = reasoning_tokens
        self.estimated_micros: int | None = None


class ChatModel(Protocol):
    name: str

    async def complete(
        self,
        messages: list[ChatCompletionMessageParam],
        *,
        max_tokens: int,
        temperature: float | None = None,
        top_p: float | None = None,
        json_mode: bool = False,
        tools: list[dict] | None = None,
        json_schema: dict | None = None,
    ) -> Completion: ...


def processing_services(model):
    scope = getattr(model, "consent_scope", None)
    identity = getattr(model, "identity", None)
    if identity and scope:
        return {identity.provider_id: (identity.display_name, identity.endpoint, scope)}
    if scope and getattr(model, "provider", None) and getattr(model, "host", None):
        return {model.provider: (model.provider, model.host, scope)}
    return {}


# Preserve the historical import without making the model contract import an adapter.
def __getattr__(name):
    if name == "DeepSeek":
        from .providers.deepseek import DeepSeek

        return DeepSeek
    raise AttributeError(name)
