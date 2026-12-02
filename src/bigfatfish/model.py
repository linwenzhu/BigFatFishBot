import asyncio
import re
from dataclasses import dataclass
from typing import Protocol

import httpx
from openai import APIError, AsyncOpenAI
from openai.types.chat import ChatCompletionMessageParam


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


class ModelUnavailable(Exception):
    pass


class EmptyCompletion(ModelUnavailable):
    def __init__(self, reason: str, prompt_tokens: int = 0, completion_tokens: int = 0) -> None:
        super().__init__(reason)
        self.prompt_tokens = prompt_tokens
        self.completion_tokens = completion_tokens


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


class DeepSeek:
    def __init__(
        self, key: str, base_url: str, name: str, timeout: float, *, http: httpx.AsyncClient
    ) -> None:
        self.name = name
        self.timeout = timeout
        self.client = AsyncOpenAI(
            api_key=key, base_url=base_url, timeout=timeout, max_retries=0, http_client=http
        )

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
        try:
            async with asyncio.timeout(self.timeout):
                result = await self.client.chat.completions.create(
                    model=self.name,
                    messages=messages,
                    max_tokens=max_tokens,
                    extra_body={"thinking": {"type": "disabled"}},
                    **parameters,
                )
        except (APIError, TimeoutError, ValueError, TypeError) as error:
            raise ModelUnavailable(type(error).__name__) from None
        message = result.choices[0].message if result.choices else None
        text = (message.content or "").strip() if message else ""
        calls = (
            tuple(
                ToolCall(call.id, call.function.name, call.function.arguments)
                for call in (message.tool_calls or [])
                if call.type == "function"
            )
            if message
            else ()
        )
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
        return Completion(
            text,
            usage.prompt_tokens if usage else 0,
            usage.completion_tokens if usage else 0,
            calls,
            steps,
            cache if type(cache) is int and 0 <= cache <= usage.prompt_tokens else None,
            result.model if re.fullmatch(r"[a-zA-Z0-9._/-]{1,96}", result.model or "") else None,
        )
