"""Model HTTP pools owned by one Core or CLI invocation."""

from contextlib import AsyncExitStack
from contextvars import ContextVar

import httpx

active_model_attempt: ContextVar = ContextVar("active_model_attempt", default=None)


async def count_post(request: httpx.Request) -> None:
    turn = active_model_attempt.get()
    if turn is not None and request.method == "POST":
        turn.http_posts += 1


_proxy_client = httpx.AsyncClient


class ProviderHTTP(httpx.AsyncClient):
    """Adapters borrow clients. Only the enclosing application closes them."""

    def __init__(self, **options):
        super().__init__(follow_redirects=False, **options)
        self.event_hooks["request"].append(count_post)
        self._proxy_stack = AsyncExitStack()
        self._proxies: dict[str, httpx.AsyncClient] = {}

    def for_proxy(self, proxy: str) -> httpx.AsyncClient:
        if self.is_closed:
            raise RuntimeError("model transport is closed")
        if proxy not in self._proxies:
            client = _proxy_client(proxy=proxy, trust_env=False, follow_redirects=False)
            client.event_hooks["request"].append(count_post)
            self._proxy_stack.push_async_callback(client.aclose)
            self._proxies[proxy] = client
        return self._proxies[proxy]

    async def __aexit__(self, *exc_info):
        try:
            await self._proxy_stack.aclose()
        finally:
            await super().__aexit__(*exc_info)

    async def aclose(self) -> None:
        try:
            await self._proxy_stack.aclose()
        finally:
            await super().aclose()
