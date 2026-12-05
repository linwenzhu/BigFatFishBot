"""Apply network policy and reservations before calling a provider."""

import asyncio
import time
from dataclasses import replace

from ..budget import BudgetExceeded
from ..model import ModelUnavailable
from ..settings import REST_PRICE_MICROS
from .providers import (
    RETRYABLE,
    DeepSeekFetchProvider,
    DeepSeekNativeSearchProvider,
    DeepSeekREST,
    DeepSeekSearchProvider,
    FetchResponse,
    LocalFetchProvider,
    SearchResponse,
)
from .search_context import SearchCache
from .tools import Result


class Network:
    def __init__(self, store, settings, *, active_provider=None):
        self.store = store
        self.settings = settings
        key = settings.deepseek_api_key.get_secret_value() if settings.deepseek_api_key else ""
        rest = DeepSeekREST(key)
        self.rest_search = DeepSeekSearchProvider(rest)
        self.rest_fetch = DeepSeekFetchProvider(rest, settings.agent_remote_fetch_hosts)
        self.local_fetch = LocalFetchProvider()
        self.cache = SearchCache(settings.agent_cache_capacity)
        self.active_provider = active_provider or (lambda: settings.model_provider)

    def search_backends(self):
        name = self.settings.agent_search_provider
        native = (
            self.active_provider() == "deepseek"
            and self.settings.deepseek_base_url.host == "api.deepseek.com"
        )
        native = ["deepseek_native"] if native else []
        rest = ["deepseek_rest"] if self.settings.agent_rest_enabled else []
        if name == "deepseek_native":
            return native
        if name == "deepseek_rest":
            return rest
        return rest + (native if self.settings.agent_search_fallback == "deepseek_native" else [])

    def fetch_available(self):
        return self.settings.agent_fetch_provider != "deepseek_rest" or (
            self.settings.agent_rest_enabled and bool(self.settings.agent_remote_fetch_hosts)
        )

    def turn(self, user, revision, verified, authorized):
        return NetworkTurn(self, user, revision, verified, authorized)


class NetworkTurn:
    def __init__(self, network, user, revision, verified, authorized):
        self.network = network
        self.user = user
        self.revision = revision
        self.authorized = authorized
        self.search_left = 2 if verified else 1
        self.fetch_left = 2 if verified else 1
        self.deadline = time.monotonic() + network.settings.agent_timeout

    async def attempt(self, name, operation, call):
        price = REST_PRICE_MICROS if name == "deepseek_rest" else 0
        settings = self.network.settings
        store = self.network.store
        if not await self.authorized():
            return None
        day = await store.reserve_network(
            self.user,
            self.revision,
            name,
            operation,
            price,
            settings.agent_rest_daily_cost_micros,
            settings.agent_network_daily,
        )
        if day is None:
            return None
        start = time.monotonic()
        try:
            response = await call()
        except BudgetExceeded:
            response = SearchResponse(error="model_budget")
        except ModelUnavailable:
            response = SearchResponse(error="upstream", billing="unknown")
        # Cancellation after dispatch leaves the conservative reservation in place.
        if isinstance(response, SearchResponse):
            success = bool(response.hits)
            usage = (response.input_tokens, response.output_tokens)
        else:
            success = not response.result.error
            usage = (0, 0)
        await store.settle_network(
            day,
            self.user,
            name,
            operation,
            response.billing,
            success,
            price,
            round((time.monotonic() - start) * 1000),
            usage,
        )
        return response

    async def can_retry(self, error, retry_after, left):
        delay = max(0.15, retry_after)
        if error not in RETRYABLE or not left or time.monotonic() + delay + 1 > self.deadline:
            return False
        await asyncio.sleep(delay)
        return True

    async def search(self, request, native, *, safe_hit):
        response = SearchResponse(error="provider_not_configured")
        for name in self.network.search_backends():
            status, cached = self.network.cache.get(name, request)
            await self.network.store.count_tool(self.user, f"search_cache_{status}", None, 0)
            if cached:
                hits = tuple(hit for hit in cached.hits if safe_hit(hit))
                return replace(
                    cached,
                    hits=hits,
                    error=None if hits else "no_usable_sources",
                    input_tokens=0,
                    output_tokens=0,
                )
            provider = (
                self.network.rest_search
                if name == "deepseek_rest"
                else DeepSeekNativeSearchProvider(native)
            )
            while self.search_left:
                self.search_left -= 1
                response = await self.attempt(
                    name, "search", lambda provider=provider: provider.search(request)
                )
                if response is None:
                    return SearchResponse(error="network_budget")
                if response.hits:
                    hits = tuple(hit for hit in response.hits if safe_hit(hit))
                    if hits:
                        self.network.cache.put(name, request, replace(response, hits=hits))
                        return replace(response, hits=hits)
                    return replace(response, hits=(), error="no_usable_sources")
                # Keep one remaining attempt for a configured backup rather than retrying the failing REST endpoint.
                if len(self.network.search_backends()) > 1 and name == "deepseek_rest":
                    break
                if not await self.can_retry(response.error, response.retry_after, self.search_left):
                    break
            if response.error not in RETRYABLE | {"provider_not_configured", "upstream"}:
                break
        return response

    async def fetch(self, request):
        name = self.network.settings.agent_fetch_provider
        response = FetchResponse(Result(error="network_budget"))
        remote = self.network.rest_fetch
        use_rest = name == "deepseek_rest" or (
            name == "auto"
            and self.network.settings.agent_rest_enabled
            and await remote.eligible(request.url)
        )
        if use_rest and (
            not self.network.settings.agent_rest_enabled or not await remote.eligible(request.url)
        ):
            return FetchResponse(Result(error="remote_fetch_not_allowed"))
        provider = remote if use_rest else self.network.local_fetch
        provider_name = "deepseek_rest" if use_rest else "local"
        while self.fetch_left:
            self.fetch_left -= 1
            response = await self.attempt(provider_name, "fetch", lambda: provider.fetch(request))
            if response is None:
                return FetchResponse(Result(error="network_budget"))
            if not await self.can_retry(
                response.result.error, response.retry_after, self.fetch_left
            ):
                break
        return response
