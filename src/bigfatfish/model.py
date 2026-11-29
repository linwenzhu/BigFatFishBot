import asyncio
from dataclasses import dataclass
from typing import Protocol

import httpx
from openai import APIError, AsyncOpenAI
from openai.types.chat import ChatCompletionMessageParam


@dataclass(frozen=True)
class Completion:
    text: str
    prompt_tokens: int = 0
    completion_tokens: int = 0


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
    ) -> Completion:
        parameters = {"response_format": {"type": "json_object"}} if json_mode else {}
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
        text = (result.choices[0].message.content or "").strip() if result.choices else ""
        usage = result.usage
        if not text:
            raise EmptyCompletion(
                "empty_completion",
                usage.prompt_tokens if usage else 0,
                usage.completion_tokens if usage else 0,
            )
        return Completion(
            text, usage.prompt_tokens if usage else 0, usage.completion_tokens if usage else 0
        )
