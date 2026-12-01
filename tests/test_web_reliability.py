import json
import sqlite3
from contextlib import closing
from datetime import date

import httpx
import pytest
from test_agent_tools import Model, approved

from bigfatfish.agent.network import Network
from bigfatfish.agent.providers import (
    DeepSeekFetchProvider,
    DeepSeekREST,
    DeepSeekSearchProvider,
    FetchRequest,
    FetchResponse,
    SearchRequest,
)
from bigfatfish.agent.runtime import allowed_external, route
from bigfatfish.agent.search_context import SearchCache, clean_citations, combination_supported
from bigfatfish.agent.tools import Result, Source
from bigfatfish.agent.web import select_passages
from bigfatfish.bot import Bot
from bigfatfish.settings import Settings
from bigfatfish.store import Store

URL = "https://api-docs.deepseek.com/guides/search/"
OTHER = "https://example.org/deepseek"
HIT = {
    "title": "DeepSeek Search and Fetch",
    "url": URL,
    "snippet": "DeepSeek Search costs $0.75 per thousand successful requests.",
    "summary": "Public terms and official DeepSeek Search API fees",
    "content": "",
    "date": "2026-11-01T04:00:00Z",
    "rerank_score": 2.5,
    "authority": 4,
}


def module_settings(**options):
    config = dict(
        agent_web_enabled=True,
        agent_search_provider="deepseek_rest",
        agent_rest_enabled=True,
        deepseek_api_key="mock-integration-credential",
        agent_rest_daily_cost_micros=3000,
    )
    return Settings(_env_file=None, **(config | options))


def rest(handler):
    return DeepSeekREST("mock-integration-credential", transport=httpx.MockTransport(handler))


async def test_search_contract_preserves_fields_and_filters():
    def handle(request):
        assert request.url == "https://api.deepseek.com/v1/tools/search"
        assert request.headers["Authorization"] == "Bearer mock-integration-credential"
        assert json.loads(request.content) == {
            "query": "DeepSeek lang:en after:2026-10-01 site:api-docs.deepseek.com",
            "count": 5,
            "need_content": False,
        }
        return httpx.Response(
            200,
            json={
                "results": [
                    HIT,
                    HIT | {"url": URL + "?utm_source=example"},
                    HIT | {"date": None},
                    HIT | {"url": OTHER},
                ]
            },
        )

    result = await DeepSeekSearchProvider(rest(handle)).search(
        SearchRequest(
            "DeepSeek", language="en", after=date(2026, 10, 1), site="api-docs.deepseek.com"
        )
    )
    assert result.billing == "billable"
    (hit,) = result.hits
    assert (hit.provider, hit.relevance_score, hit.authority_score) == ("deepseek_rest", 2.5, 4)
    assert hit.source.published_at == "2026-11-01"
    assert hit.source.url == URL and hit.content == ""
    assert "fees" in hit.summary


@pytest.mark.parametrize(
    ("status", "body", "error", "cost"),
    [
        (400, {}, "bad_request", "free"),
        (401, {}, "authentication_failed", "free"),
        (402, {}, "insufficient_balance", "free"),
        (403, {}, "provider_refused", "free"),
        (404, {}, "unavailable_page", "free"),
        (408, {}, "request_timeout", "free"),
        (429, {}, "rate_limited", "free"),
        (504, {}, "provider_error", "free"),
        (200, {"results": []}, "no_sources", "free"),
        (200, {}, "invalid_response", "unknown"),
        (200, {"results": [{"url": "http://127.0.0.1/"}]}, "no_usable_sources", "billable"),
    ],
)
async def test_rest_response_classifications(status, body, error, cost):
    provider = DeepSeekSearchProvider(
        rest(lambda _: httpx.Response(status, json=body, headers={"Retry-After": "3"}))
    )
    result = await provider.search(SearchRequest("DeepSeek"))
    assert result.error == error and result.billing == cost
    if status == 429:
        assert result.retry_after == 3


async def test_remote_fetch_calls_only_the_verified_origin():
    called = []

    async def resolver(host, port):
        assert port == 443
        if host == "private.example.org":
            raise ValueError
        return "93.184.216.34"

    def handle(request):
        assert request.url == "https://api.deepseek.com/v1/tools/fetch"
        assert json.loads(request.content) == {"url": URL}
        called.append(True)
        return httpx.Response(
            200, json={"title": "Search guide", "content": "Heading\nFees per request."}
        )

    provider = DeepSeekFetchProvider(
        rest(handle), frozenset({"api-docs.deepseek.com", "private.example.org"}), resolver=resolver
    )
    for bad in [
        "https://private.example.org/a",
        OTHER,
        "http://api-docs.deepseek.com/a",
        URL + "?token=private",
    ]:
        assert (await provider.fetch(FetchRequest(bad))).result.error == "remote_fetch_not_allowed"
    result = await provider.fetch(FetchRequest(URL, "fees"))
    assert result.billing == "billable" and result.result.sources[0].url == URL
    assert called == [True]


async def test_timeout_reservation_is_conservative_and_does_not_retry_quick():
    def timeout(request):
        raise httpx.ReadTimeout("test timeout", request=request)

    async with Store.open(":memory:") as db:
        await approved(db, "a")
        network = Network(db, module_settings(agent_rest_daily_cost_micros=750))
        network.rest_search = DeepSeekSearchProvider(rest(timeout))

        async def authorized():
            return True

        async def native(query):
            pytest.fail("unexpected native model")

        quick = network.turn("a", "", False, authorized)
        error = await quick.search(SearchRequest("public product"), native, safe_hit=lambda _: True)
        assert error.error == "timeout"
        blocked = await network.turn("a", "", True, authorized).search(
            SearchRequest("different"), native, safe_hit=lambda _: True
        )
        assert blocked.error == "network_budget"
        values = await db._rows(
            "SELECT attempts,succeeded,failed,unknown,cost FROM network_daily WHERE scope='global'"
        )
        assert values == [(1, 0, 0, 1, 750)]


async def test_verified_retry_and_explicit_fallback_constraints():
    statuses = iter([429, 200, 429, 429, 429])

    def handle(request):
        status = next(statuses)
        return httpx.Response(status, json={"results": [HIT]}, headers={"Retry-After": "0"})

    async with Store.open(":memory:") as db:
        await approved(db, "a")

        async def authorized():
            return True

        native_queries = []

        async def native(query):
            from bigfatfish.model import Completion

            native_queries.append(query)
            return Completion(
                "",
                1000,
                15,
                (),
                (
                    {
                        "calls": [
                            {"type": "deepseek_web_search", "status": "completed", "sources": [HIT]}
                        ]
                    },
                ),
            )

        net = Network(db, module_settings(agent_rest_daily_cost_micros=6000))
        net.rest_search = DeepSeekSearchProvider(rest(handle))
        first = await net.turn("a", "", True, authorized).search(
            SearchRequest("retry"), native, safe_hit=lambda _: True
        )
        assert first.hits and not native_queries
        auto = Network(
            db,
            module_settings(agent_search_provider="auto", agent_search_fallback="deepseek_native"),
        )
        auto.rest_search = net.rest_search
        assert (
            await auto.turn("a", "", False, authorized).search(
                SearchRequest("quick"), native, safe_hit=lambda _: True
            )
        ).error == "rate_limited"
        assert not native_queries
        assert (
            await auto.turn("a", "", True, authorized).search(
                SearchRequest("fallback"), native, safe_hit=lambda _: True
            )
        ).hits
        assert native_queries == ["fallback"]
        ledger = await db._rows(
            "SELECT provider,sum(attempts),sum(cost) FROM network_daily WHERE scope='global' GROUP BY provider"
        )
        assert ledger == [("deepseek_native", 1, 0), ("deepseek_rest", 4, 750)]


def test_cache_ttl_filters_and_explicit_refresh():
    from bigfatfish.agent.providers import SearchResponse

    now = [0]
    cache = SearchCache(1, clock=lambda: now[0])
    result = SearchResponse()
    fast = SearchRequest("DeepSeek", fresh=True)
    cache.put("rest", fast, result)
    assert cache.get("native", fast)[0] == "miss"
    assert cache.get("rest", SearchRequest("DeepSeek", language="en", fresh=True))[0] == "miss"
    now[0] = 60
    assert cache.get("rest", fast)[0] == "expired"
    normal = SearchRequest("DeepSeek")
    cache.put("rest", normal, result)
    assert cache.get("rest", normal)[0] == "hit"
    assert cache.get("rest", SearchRequest("DeepSeek", refresh=True))[0] == "refresh"
    assert cache.get("rest", normal)[0] == "miss"


async def test_cache_no_extra_fees_scope_followup_and_forget(tmp_path):
    seen = []

    def handle(request):
        payload = json.loads(request.content)
        seen.append(payload)
        return httpx.Response(200, json={"results": [HIT]})

    async with Store.open(tmp_path / "db.sqlite") as db:
        await approved(db, "a", "b")
        bot = Bot(module_settings(), db, Model())
        bot.agent.network.rest_search = DeepSeekSearchProvider(rest(handle))
        await db.save_turn("a", "SYNTHETIC_PRIVATE_CONTEXT", "earlier")
        assert URL in await bot.chat("a", "DeepSeek 最新模型")
        assert URL in await bot.chat("b", "DeepSeek 最新模型")
        assert len(seen) == 1
        assert "SYNTHETIC_PRIVATE_CONTEXT" not in json.dumps(seen)
        assert "SYNTHETIC_PRIVATE_CONTEXT" in str(bot.model.calls[0])
        assert URL in await bot.chat("a", "它的价格呢？")
        assert seen[1]["query"].startswith("DeepSeek 价格")
        role = bot.personas.registry.get("default").model_copy(update={"id": "other"})
        assert "哪个公开" in await bot.chat("a", "它的价格呢？", persona=role)
        assert "没有取得" in await bot.chat("a", "我朋友的手机号是什么", explicit_search=True)
        assert len(seen) == 2
        history = await db.history("a", 10)
        assert len(history) == 1
        await db.reset("a", forget=True)
        assert await db.search_session("a", "default") is None
        assert await db.search_session("b", "default") is not None
        stats = await db._rows("SELECT scope,attempts,cost FROM network_daily ORDER BY scope")
        assert stats == [("global", 2, 1500)]


def test_routes_use_role_configuration_and_natural_arithmetic():
    assert route("白月光是什么意思？") is None
    assert route("APHELION 最新版本", topics=["APHELION"]).kind == "canon"
    assert route("APHELION 最新版本").kind == "web_search"
    assert route("帮我算一下 17*3 等于多少").raw == "17*3"
    assert route("收入从100到130，增长率是多少").kind == "calculation_plan"
    assert allowed_external("DeepSeek after:2025-01-01 site:api-docs.deepseek.com", lambda _: False)
    assert not allowed_external("DeepSeek site:printer.local", lambda _: False)


def test_citations_require_injected_id_and_direct_combination_evidence():
    source = Source(title="Public", url=URL, tool="web_search", fetched_at=10)
    assert clean_citations(
        "假 https://invented.example [S1] [S1000000000] 正 [S3] [S3]", {3: source}
    ) == ("假    正 [S3]", ((3, source),))
    question = "DeepSeek Web Tools JSON Output can they work in same request?"
    assert not combination_supported(
        question, ["Web Tools supports search.", "JSON Output supports formatting."]
    )
    assert not combination_supported(
        question, ["This portal only lists Web Tools with JSON Output docs."]
    )
    assert combination_supported(
        question, ["Web Tools cannot use JSON Output in the same request."]
    )
    long = (
        "navigation is repetitive\n" * 300
    ) + "Web Tools cannot use JSON Output in the same request."
    assert "same request" in select_passages(long, question, limit=260)


async def test_verified_reads_relevant_section_preserves_citations_and_state():
    def handle(request):
        return httpx.Response(200, json={"results": [HIT | {"snippet": "Web Tools tool data"}]})

    async with Store.open(":memory:") as db:
        await approved(db, "a")
        bot = Bot(module_settings(experimental_director=True), db, Model())
        bot.agent.network.rest_search = DeepSeekSearchProvider(rest(handle))
        called = []

        class Reader:
            async def fetch(self, request):
                called.append(request.url)
                source = Source(title="Official docs", url=URL, tool="read_url", fetched_at=42)
                return FetchResponse(
                    Result("Web Tools cannot use JSON Output in the same request.", (source,))
                )

        bot.agent.network.local_fetch = Reader()
        role = bot.personas.registry.get("default").model_copy(
            update={"story_tracks": {"work": "Rehearsal"}}
        )
        await db.save_turn("a", "此前公开角色称呼", "角色回应")
        answer = await bot.chat(
            "a",
            "DeepSeek Web Tools 和 JSON Output 能否同时使用？",
            persona=role,
            explicit_search=True,
        )
        assert URL in answer and called == [URL]
        assert "此前公开角色称呼" in str(bot.model.calls[-1][0])
        assert not await db._rows("SELECT 1 FROM director_state")
        assert len(await db.history("a", 10)) == 1


async def test_v8_copy_migration_and_original_backup(tmp_path):
    path = tmp_path / "old.sqlite3"
    async with Store.open(path) as db:
        await approved(db, "test")
        await db.save_turn("test", "legacy question", "legacy answer")
    with closing(sqlite3.connect(path)) as db:
        db.execute("DROP TABLE search_sessions")
        db.execute("DROP TABLE network_daily")
        db.execute("DROP TABLE tool_dialogue")
        db.execute("PRAGMA user_version=8")
        db.commit()
    for _ in range(2):
        async with Store.open(path) as db:
            assert await db._rows("PRAGMA user_version") == [(10,)]
            assert await db._rows("PRAGMA integrity_check") == [("ok",)]
            assert not await db._rows("PRAGMA foreign_key_check")
            assert (await db.history("test", 1))[0][1:] == ("legacy question", "legacy answer")
    (backup,) = (tmp_path / "backups").glob("*.sqlite3")
    with closing(sqlite3.connect(backup)) as db:
        assert db.execute("PRAGMA user_version").fetchone() == (8,)
        assert db.execute("PRAGMA integrity_check").fetchone() == ("ok",)
