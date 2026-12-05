import asyncio
import re
from dataclasses import dataclass, field
from typing import Protocol

import httpx
from openai import APIError, AsyncOpenAI
from openai.types.chat import ChatCompletionMessageParam

PRICE_UNIT = 1_000_000
MODEL_ID = re.compile(r"[a-zA-Z0-9._:/-]{1,96}")


@dataclass(frozen=True)
class ModelRates:
    input: int
    output: int
    cached: int | None = None
    write: int = 0

    def cost(self, prompt, completion, *, cached=None, write=None):
        # Without cache attribution, price each plausible unknown input token at its highest rate.
        remaining = prompt
        numerator = completion * self.output
        if cached is not None and 0 <= cached <= remaining:
            numerator += cached * (self.cached if self.cached is not None else self.input)
            remaining -= cached
        if write is not None and 0 <= write <= remaining:
            numerator += write * (self.write or self.input)
            remaining -= write
            numerator += remaining * (
                self.input if cached is not None else max(self.input, self.cached or 0)
            )
        else:
            numerator += remaining * max(self.input, self.write, self.cached or 0)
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


class EmptyCompletion(ModelUnavailable):
    def __init__(
        self,
        reason: str,
        prompt_tokens: int = 0,
        completion_tokens: int = 0,
        *,
        cached_input_tokens: int | None = None,
        cache_write_tokens: int | None = None,
    ) -> None:
        super().__init__(reason)
        self.prompt_tokens = prompt_tokens
        self.completion_tokens = completion_tokens
        self.cached_input_tokens = cached_input_tokens
        self.cache_write_tokens = cache_write_tokens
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
    ) -> Completion: ...


class OpenAIChat:
    def __init__(
        self, key: str, base_url: str, name: str, timeout: float, *, http: httpx.AsyncClient
    ) -> None:
        self.name = name
        self.timeout = timeout
        self.client = AsyncOpenAI(
            api_key=key, base_url=base_url, timeout=timeout, max_retries=0, http_client=http
        )

    async def models(self) -> set[str]:
        try:
            async with asyncio.timeout(self.timeout):
                page = await self.client.models.list()
            return {model.id for model in page.data if MODEL_ID.fullmatch(model.id)}
        except (APIError, TimeoutError, ValueError, TypeError, AttributeError) as error:
            raise ModelUnavailable(type(error).__name__) from None

    async def request(self, messages, **parameters):
        try:
            async with asyncio.timeout(self.timeout):
                return await self.client.chat.completions.create(
                    model=self.name, messages=messages, **parameters
                )
        except (APIError, TimeoutError, ValueError, TypeError) as error:
            raise ModelUnavailable(type(error).__name__) from None


def actual_id(value):
    return value if isinstance(value, str) and MODEL_ID.fullmatch(value) else None


def function_calls(message):
    return (
        tuple(
            ToolCall(call.id, call.function.name, call.function.arguments)
            for call in (message.tool_calls or [])
            if call.type == "function"
        )
        if message
        else ()
    )


class DeepSeek(OpenAIChat):
    provider = "deepseek"
    last_model_id: str | None = None

    async def complete(
        self,
        messages: list[ChatCompletionMessageParam],
        *,
        max_tokens: int,
        temperature: float | None = None,
        top_p: float | None = None,
        json_mode: bool = False,
        tools: list[dict] | None = None,
    ) -> Completion:
        parameters = {"response_format": {"type": "json_object"}} if json_mode else {}
        if tools:
            parameters["tools"] = tools
        if temperature is not None:
            parameters["temperature"] = temperature
        if top_p is not None:
            parameters["top_p"] = top_p
        result = await self.request(
            messages,
            max_tokens=max_tokens,
            extra_body={"thinking": {"type": "disabled"}},
            **parameters,
        )
        message = result.choices[0].message if result.choices else None
        text = (message.content or "").strip() if message else ""
        calls = function_calls(message)
        raw_web = (message.model_extra or {}).get("server_tool_calls", []) if message else []
        steps = (
            tuple(step for step in raw_web[:8] if isinstance(step, dict))
            if isinstance(raw_web, list)
            else ()
        )
        usage = result.usage
        if not text and not calls and not steps:
            raise EmptyCompletion(
                "empty_completion",
                usage.prompt_tokens if usage else 0,
                usage.completion_tokens if usage else 0,
            )
        cache = None
        if usage:
            cache = (usage.model_extra or {}).get("prompt_cache_hit_tokens")
            if cache is None and usage.prompt_tokens_details:
                cache = usage.prompt_tokens_details.cached_tokens
        self.last_model_id = actual_id(result.model)
        return Completion(
            text,
            usage.prompt_tokens if usage else 0,
            usage.completion_tokens if usage else 0,
            calls,
            steps,
            cache if type(cache) is int and 0 <= cache <= usage.prompt_tokens else None,
            self.last_model_id,
        )
