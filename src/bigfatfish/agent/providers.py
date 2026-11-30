"""Search and fetch backends accept public data only. Admission and accounting live in Runtime."""

import asyncio
import json
import math
import time
from collections.abc import Awaitable, Callable
from dataclasses import dataclass
from datetime import date, datetime, timezone
from email.utils import parsedate_to_datetime
from typing import Protocol

import httpx

from ..model import Completion
from .tools import Result, Source
from .web import URL_RE, public_url, read_page, resolve, select_passages

REST_ORIGIN = "https://api.deepseek.com"
RETRYABLE = {"request_timeout", "rate_limited", "provider_error", "timeout", "disconnected"}
STATUS_ERRORS = {
    400: "bad_request",
    401: "authentication_failed",
    402: "insufficient_balance",
    403: "provider_refused",
    404: "unavailable_page",
    408: "request_timeout",
    413: "request_too_large",
    429: "rate_limited",
}


@dataclass(frozen=True)
class SearchRequest:
    query: str
    count: int = 5
    language: str | None = None
    after: date | None = None
    before: date | None = None
    site: str | None = None
    fresh: bool = False
    refresh: bool = False

    def wire_query(self):
        filters = (
            ("lang", self.language),
            ("after", self.after),
            ("before", self.before),
            ("site", self.site),
        )
        return " ".join([self.query] + [f"{key}:{value}" for key, value in filters if value])


@dataclass(frozen=True)
class SearchHit:
    source: Source
    provider: str
    snippet: str = ""
    summary: str = ""
    content: str = ""
    relevance_score: float | None = None
    authority_score: float | None = None


@dataclass(frozen=True)
class SearchResponse:
    hits: tuple[SearchHit, ...] = ()
    error: str | None = None
    billing: str = "free"
    retry_after: float = 0
    input_tokens: int = 0
    output_tokens: int = 0


@dataclass(frozen=True)
class FetchRequest:
    url: str
    query: str = ""


@dataclass(frozen=True)
class FetchResponse:
    result: Result
    billing: str = "free"
    retry_after: float = 0


class SearchProvider(Protocol):
    async def search(self, request: SearchRequest) -> SearchResponse: ...


class FetchProvider(Protocol):
    async def fetch(self, request: FetchRequest) -> FetchResponse: ...


@dataclass(frozen=True)
class RESTReply:
    data: dict | None = None
    error: str | None = None
    billing: str = "free"
    retry_after: float = 0


def retry_delay(value: str | None) -> float:
    try:
        if not value:
            return 0
        if value.isdigit():
            return float(min(int(value[:10]), 86400))
        return max(
            0,
            min(86400, (parsedate_to_datetime(value) - datetime.now(timezone.utc)).total_seconds()),
        )
    except (ValueError, TypeError, OverflowError):
        return 0


class DeepSeekREST:
    def __init__(self, key: str, *, transport=None, timeout=6.0):
        self.key = key
        self.transport = transport
        self.timeout = timeout

    async def post(self, endpoint: str, payload: dict) -> RESTReply:
        if not self.key:
            return RESTReply(error="provider_not_configured")
        try:
            async with (
                asyncio.timeout(self.timeout),
                httpx.AsyncClient(
                    trust_env=False, follow_redirects=False, transport=self.transport
                ) as client,
            ):
                async with client.stream(
                    "POST",
                    f"{REST_ORIGIN}/v1/tools/{endpoint}",
                    json=payload,
                    headers={"Authorization": f"Bearer {self.key}", "Accept-Encoding": "identity"},
                ) as response:
                    if response.status_code != 200:
                        code = response.status_code
                        error = STATUS_ERRORS.get(
                            code, "provider_error" if 500 <= code < 600 else "invalid_response"
                        )
                        return RESTReply(
                            error=error,
                            retry_after=retry_delay(response.headers.get("Retry-After")),
                        )
                    if response.headers.get("content-encoding", "identity").lower() != "identity":
                        return RESTReply(error="invalid_response", billing="unknown")
                    raw = bytearray()
                    if response.is_stream_consumed:
                        raw.extend(response.content[:262145])
                    else:
                        async for piece in response.aiter_raw(chunk_size=8192):
                            raw.extend(piece)
                            if len(raw) > 262144:
                                break
                    if len(raw) > 262144:
                        return RESTReply(error="response_too_large", billing="unknown")
                    data = json.loads(raw)
                    if not isinstance(data, dict):
                        return RESTReply(error="invalid_response", billing="unknown")
                    return RESTReply(data=data)
        except (TimeoutError, httpx.TimeoutException):
            return RESTReply(error="timeout", billing="unknown")
        except httpx.HTTPError:
            return RESTReply(error="disconnected", billing="unknown")
        except (ValueError, UnicodeError):
            return RESTReply(error="invalid_response", billing="unknown")


def source_for(url: str, title, *, tool: str, published=None):
    url = str(public_url(url, display=True))
    label = " ".join(URL_RE.sub("", title if isinstance(title, str) else "").split())
    parsed = None
    if isinstance(published, str):
        try:
            parsed = date.fromisoformat(published[:10]).isoformat()
        except ValueError:
            pass
    return Source(
        title=(label or httpx.URL(url).host)[:150],
        url=url,
        tool=tool,
        fetched_at=int(time.time()),
        published_at=parsed,
    )


def search_hits(rows, provider: str, request: SearchRequest):
    def content(row, key, limit):
        value = row.get(key)
        return value[:limit] if isinstance(value, str) else ""

    def score(value, minimum, maximum):
        if type(value) in (int, float) and minimum <= value <= maximum and math.isfinite(value):
            return float(value)
        return None

    hits = []
    seen = set()
    for row in rows[:100]:
        if not isinstance(row, dict) or not isinstance(row.get("url"), str):
            continue
        try:
            source = source_for(
                row["url"],
                row.get("title"),
                tool="web_search",
                published=row.get("date") or row.get("published_at"),
            )
        except ValueError:
            continue
        published = source.published_at
        if (
            source.url in seen
            or (request.after and (not published or published < request.after.isoformat()))
            or (request.before and (not published or published >= request.before.isoformat()))
        ):
            continue
        if request.site:
            host = httpx.URL(source.url).host.casefold()
            if host != request.site and not host.endswith("." + request.site):
                continue
        seen.add(source.url)
        hits.append(
            SearchHit(
                source,
                provider,
                content(row, "snippet", 500),
                content(row, "summary", 1000),
                content(row, "content", 4000),
                score(row.get("rerank_score"), 0, 3),
                score(row.get("authority"), 0, 4),
            )
        )
        if len(hits) == request.count:
            break
    return tuple(hits)


class DeepSeekSearchProvider:
    def __init__(self, rest: DeepSeekREST):
        self.rest = rest

    async def search(self, request: SearchRequest) -> SearchResponse:
        query = request.wire_query()
        if not query.strip() or len(query) > 128 or not 1 <= request.count <= 50:
            return SearchResponse(error="bad_request")
        reply = await self.rest.post(
            "search", {"query": query, "count": request.count, "need_content": False}
        )
        if reply.error:
            return SearchResponse(
                error=reply.error, billing=reply.billing, retry_after=reply.retry_after
            )
        entries = reply.data.get("results")
        if not isinstance(entries, list):
            return SearchResponse(error="invalid_response", billing="unknown")
        if not entries:
            return SearchResponse(error="no_sources")
        hits = search_hits(entries, "deepseek_rest", request)
        return SearchResponse(hits, None if hits else "no_usable_sources", "billable")


class DeepSeekNativeSearchProvider:
    def __init__(self, complete: Callable[[str], Awaitable[Completion]]):
        self.complete = complete

    async def search(self, request: SearchRequest) -> SearchResponse:
        completion = await self.complete(request.wire_query())
        rows = []
        for step in completion.provider_web_steps:
            calls = step.get("calls")
            if not isinstance(calls, list):
                continue
            for call in calls[:5]:
                if (
                    isinstance(call, dict)
                    and call.get("type") == "deepseek_web_search"
                    and call.get("status") == "completed"
                    and isinstance(call.get("sources"), list)
                ):
                    rows.extend(call["sources"][:25])
        hits = search_hits(rows, "deepseek_native", request)
        return SearchResponse(
            hits,
            None if hits else "no_sources",
            input_tokens=completion.prompt_tokens,
            output_tokens=completion.completion_tokens,
        )


class LocalFetchProvider:
    async def fetch(self, request: FetchRequest) -> FetchResponse:
        return FetchResponse(await read_page(request.url, query=request.query))


class DeepSeekFetchProvider:
    def __init__(self, rest: DeepSeekREST, hosts: frozenset[str], *, resolver=resolve):
        self.rest = rest
        self.hosts = hosts
        self.resolve = resolver

    async def eligible(self, url: str) -> bool:
        try:
            target = public_url(url)
            if target.scheme != "https" or target.host not in self.hosts:
                return False
            await self.resolve(target.host, 443)
        except (ValueError, OSError):
            return False
        return True

    async def fetch(self, request: FetchRequest) -> FetchResponse:
        if not await self.eligible(request.url):
            return FetchResponse(Result(error="remote_fetch_not_allowed"))
        reply = await self.rest.post("fetch", {"url": request.url})
        if reply.error:
            return FetchResponse(Result(error=reply.error), reply.billing, reply.retry_after)
        title, content = reply.data.get("title"), reply.data.get("content")
        if not isinstance(title, str) or not isinstance(content, str):
            return FetchResponse(Result(error="invalid_response"), "unknown")
        if not content.strip():
            return FetchResponse(Result(error="no_content"), "unknown")
        source = source_for(request.url, title, tool="read_url")
        passage = select_passages(content[:200000], request.query)
        return FetchResponse(
            Result(passage, (source,), truncated=len(passage) < len(content)), "billable"
        )
