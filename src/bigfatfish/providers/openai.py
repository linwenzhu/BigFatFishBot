"""Chat Completions transport shared by adapters with this wire protocol."""

import asyncio

import httpx
from openai import APIError, APITimeoutError, AsyncOpenAI, RateLimitError

from ..model import MODEL_ID, ModelRateLimited, ModelTimeout, ModelUnavailable, ToolCall
from .config import CatalogEntry


class OpenAIChat:
    def __init__(
        self, key: str, base_url: str, name: str, timeout: float, *, http: httpx.AsyncClient
    ) -> None:
        if http.follow_redirects:
            raise ValueError("provider_transport_redirects_enabled")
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
        except (APITimeoutError, TimeoutError) as error:
            raise ModelTimeout(type(error).__name__) from None
        except RateLimitError:
            raise ModelRateLimited("rate_limited") from None
        except (APIError, ValueError, TypeError, AttributeError) as error:
            raise ModelUnavailable(type(error).__name__) from None

    async def catalog(self):
        return tuple(CatalogEntry(identifier) for identifier in sorted(await self.models()))

    def output_bound(self, max_tokens):
        return max_tokens

    def quality_options(self, max_tokens, options):
        return options | {"max_tokens": max_tokens}

    async def request(self, messages, **parameters):
        try:
            async with asyncio.timeout(self.timeout):
                return await self.client.chat.completions.create(
                    model=self.name, messages=messages, **parameters
                )
        except (APITimeoutError, TimeoutError) as error:
            raise ModelTimeout(type(error).__name__) from None
        except RateLimitError:
            raise ModelRateLimited("rate_limited") from None
        except (APIError, ValueError, TypeError) as error:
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
