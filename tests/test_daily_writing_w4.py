import json
from contextlib import asynccontextmanager
from dataclasses import replace
from datetime import datetime, timedelta, timezone
from types import SimpleNamespace
from zoneinfo import ZoneInfo

import httpx
import pytest
from openilink.errors import APIError
from test_daily_writing_runtime import FakeProvider, authorize, capture, message, run

from bigfatfish.channels.ilink_context import ContextCache
from bigfatfish.daily_writing.mistral import (
    MISTRAL_MODEL,
    MISTRAL_PROFILE,
    MISTRAL_RESERVE,
    MistralWriting,
)
from bigfatfish.daily_writing.planning import auto_control, available_days, preflight, queue_manual
from bigfatfish.daily_writing.provider import WritingProvider
from bigfatfish.daily_writing.settings import DailySettings
from bigfatfish.daily_writing.skill import WRITING_VERSION, instructions
from bigfatfish.model import ModelUnavailable
from bigfatfish.settings import Settings
from bigfatfish.unified.api import create_app
from bigfatfish.unified.channel import RemoteChannel
from bigfatfish.unified.service import AdapterReport


def local_day(clock):
    return datetime.fromtimestamp(clock(), ZoneInfo("Asia/Shanghai")).date()


async def settings(runtime, **changes):
    rev, config = await runtime.control.config()
    assert await runtime.control.configure(rev, config.model_copy(update=changes))


async def grant(channel, user, kind):
    notice = await channel.command(user, f"{kind} on")
    code = notice.rsplit(" ", 1)[-1].strip("。")
    assert "已记录授权" in await channel.command(user, f"confirm-{kind} {code}")


@pytest.mark.asyncio
@pytest.mark.parametrize("kind", ["qq", "ilink"])
async def test_manual_model_selection_requires_scope_grant_and_freezes_provider(tmp_path, kind):
    async with run(tmp_path) as (directory, daily, kimi, clock):
        await settings(daily, auto_enabled=False)
        channel = daily.channels[kind]
        user, neighbor = message(kind), message(kind, sender="neighbor")
        mistral = FakeProvider()
        mistral.profile = replace(
            kimi.profile,
            name=MISTRAL_PROFILE,
            key="mistral-key",
            model_id=MISTRAL_MODEL,
            manual_only=True,
        )

        @asynccontextmanager
        async def choose(config):
            provider = mistral if config.profile == MISTRAL_PROFILE else kimi
            yield provider.profile, provider

        kimi.open = choose
        for target in (user, neighbor):
            await authorize(channel, target, auto=False)
            assert "第一人称" in await channel.command(target, "pov first")
            await capture(directory, channel, target, clock, tag=target.sender)
        clock.advance(seconds=1)
        day = local_day(clock)
        plan = await preflight(channel, user.user, day, model_profile=MISTRAL_PROFILE)
        assert plan["reason"] == "provider_grant_required"
        disclosure = await channel.command(user, "model mistral")
        assert "AIHubMix" in disclosure
        code = disclosure.rsplit(" ", 1)[-1].strip("。")
        assert "已同意" in await channel.command(user, f"confirm-model mistral {code}")
        plan = await preflight(channel, user.user, day, model_profile=MISTRAL_PROFILE)
        assert not plan["reason"] and plan["skill_version"] == WRITING_VERSION
        assert (await preflight(channel, neighbor.user, day, model_profile=MISTRAL_PROFILE))[
            "reason"
        ] == "provider_grant_required"
        app = create_app(directory, {"qq": "q" * 32, "ilink": "w" * 32}, admin_key="x" * 48)
        origin = "http://127.0.0.1"
        async with httpx.AsyncClient(
            transport=httpx.ASGITransport(app=app), base_url=origin
        ) as client:
            path = "/v2/admin/daily-writing"
            login = await client.post(
                "/v2/admin/login", json={"credential": "x" * 48}, headers={"Origin": origin}
            )
            headers = {"Origin": origin, "X-CSRF-Token": login.json()["csrf"]}
            entries = (await client.get(path)).json()["entries"]
            aliases = {entry["user"] for entry in entries}
            assert len(aliases) == 2
            # Entries in the fixture have the same creation time. The granted account
            # is the only one whose selected Mistral preview can pass.
            for alias in aliases:
                body = {"channel": kind, "user": alias, "day": str(day), "profile": MISTRAL_PROFILE}
                view = (await client.get(path + "/preview", params=body)).json()
                if not view["reason"]:
                    break
            assert view["model"] == MISTRAL_MODEL and "binding" not in view
            assert view["narration"] == "first"
            body["action"] = "generate"
            confirmed = await client.post(path + "/confirm", json=body, headers=headers)
            assert confirmed.status_code == 200
            completed = await client.post(
                path + "/operation",
                json=body | {"confirmation": confirmed.json()["confirmation"]},
                headers=headers,
            )
            assert completed.status_code == 200, completed.text
            key = completed.json()["id"]
        default = await preflight(channel, neighbor.user, day)
        await queue_manual(channel, neighbor.user, default, "generate_only")
        await daily.tick()
        assert len(mistral.calls) == len(kimi.calls) == 1
        for model in (mistral, kimi):
            assert model.calls[0][0][0]["content"].startswith(
                instructions("D", version=WRITING_VERSION, narration="first")
            )
        assert await channel.bot.store._rows(
            "SELECT actual_model,status FROM dw_jobs WHERE id=?", (key,)
        ) == [(MISTRAL_MODEL, "generated")]


@pytest.mark.asyncio
async def test_revoking_mistral_after_queue_does_not_send_or_use_kimi(tmp_path):
    async with run(tmp_path) as (directory, daily, kimi, clock):
        await settings(daily, auto_enabled=False)
        channel, user = daily.channels["qq"], message()
        await authorize(channel, user, auto=False)
        await capture(directory, channel, user, clock)
        clock.advance(seconds=1)
        mistral = replace(
            kimi.profile,
            name=MISTRAL_PROFILE,
            key="mistral-key",
            model_id=MISTRAL_MODEL,
            manual_only=True,
        )

        @asynccontextmanager
        async def choose(config):
            yield (mistral if config.profile == MISTRAL_PROFILE else kimi.profile), kimi

        kimi.open = choose
        code = (await channel.command(user, "model mistral")).rsplit(" ", 1)[-1].strip("。")
        await channel.command(user, f"confirm-model mistral {code}")
        plan = await preflight(channel, user.user, local_day(clock), model_profile=MISTRAL_PROFILE)
        key = await queue_manual(channel, user.user, plan, "generate_only")
        await channel.command(user, "model mistral off")
        await daily.tick()
        assert not kimi.calls
        assert await channel.bot.store._rows("SELECT reason FROM dw_jobs WHERE id=?", (key,)) == [
            ("snapshot_changed",)
        ]
        assert (await channel.subscription(user.user))[5] is not None


@pytest.mark.asyncio
async def test_mistral_wire_uses_low_and_verified_model_header_without_retries():
    requests = []

    def reply(request):
        requests.append(request)
        return httpx.Response(
            200,
            headers={"X-Aihubmix-Model": MISTRAL_MODEL},
            json={
                "choices": [
                    {
                        "finish_reason": "stop",
                        "message": {"content": "{}", "reasoning_content": "private"},
                    }
                ],
                "usage": {
                    "prompt_tokens": 200,
                    "completion_tokens": 1800,
                    "completion_tokens_details": {"reasoning_tokens": 1600},
                },
            },
        )

    async with httpx.AsyncClient(transport=httpx.MockTransport(reply)) as http:
        model = MistralWriting(http, "synthetic", 30)
        result = await model.complete(
            [{"role": "user", "content": "synthetic"}], max_tokens=1800, json_mode=True
        )
    (request,) = requests
    body = json.loads(request.content)
    assert body["reasoning_effort"] == "low" and body["max_tokens"] == 1800 + MISTRAL_RESERVE
    assert result.model_version == MISTRAL_MODEL and result.reasoning_tokens == 1600
    assert result.text == "{}" and "private" not in repr(result)


@pytest.mark.asyncio
async def test_today_cutoff_http_auth_review_and_duplicate(tmp_path):
    async with run(tmp_path) as (directory, daily, fake, clock):
        await settings(daily, auto_enabled=False)
        channel, user = daily.channels["qq"], message()
        await authorize(channel, user, auto=False)
        await capture(directory, channel, user, clock, 31)
        clock.advance(seconds=1)
        await channel.bot.store._write("UPDATE inbound_tasks SET payload=NULL")
        app = create_app(directory, {"qq": "q" * 32, "ilink": "w" * 32}, admin_key="x" * 48)
        origin = "http://127.0.0.1"
        async with httpx.AsyncClient(
            transport=httpx.ASGITransport(app=app), base_url=origin
        ) as client:
            path = "/v2/admin/daily-writing"
            login = await client.post(
                "/v2/admin/login", json={"credential": "x" * 48}, headers={"Origin": origin}
            )
            headers = {"Origin": origin, "X-CSRF-Token": login.json()["csrf"]}
            assert (await client.get(path)).status_code == 200
            user_alias = (await client.get(path)).json()["entries"][0]["user"]
            route = {"channel": "qq", "user": user_alias}
            request = {**route, "action": "generate", "day": str(local_day(clock))}
            confirmed = await client.post(path + "/confirm", json=request, headers=headers)
            assert confirmed.status_code == 200, confirmed.text
            plan = confirmed.json()["preview"]
            assert plan["partial"] and plan["count"] == 62
            clock.advance(seconds=1)
            await capture(directory, channel, user, clock, tag="cutoff-late")
            after = await client.post(
                path + "/operation",
                json=request | {"confirmation": confirmed.json()["confirmation"]},
                headers=headers,
            )
            assert after.status_code == 200, after.text
            key = after.json()["id"]
            await daily.tick()
            assert len(fake.calls) == 1, await channel.bot.store._rows(
                "SELECT status,reason FROM dw_jobs"
            )
            assert "cutoff-late" not in str(fake.calls[0][0])
            assert await channel.bot.store._rows("SELECT intent FROM dw_jobs") == [(None,)]
            assert (
                await client.get(path + "/article", params=route | {"article": key})
            ).status_code == 404
            await grant(channel, user, "review")
            assert (await client.get(path + "/article", params=route | {"article": key})).json()[
                "title"
            ] == "晚灯"
            await channel.command(user, "review off")
            assert (
                await client.get(path + "/article", params=route | {"article": key})
            ).status_code == 404
            assert (
                await client.get(path + "/preview", params=route | {"day": "2099-01-01"})
            ).status_code == 409
            plan = await preflight(channel, user.user, local_day(clock))
            assert plan["existing"] == key
            assert await queue_manual(channel, user.user, plan, "generate_only") == key
            await daily.tick()
            assert len(fake.calls) == 1


@pytest.mark.asyncio
async def test_historical_consent_and_retention(tmp_path):
    async with run(tmp_path) as (directory, daily, fake, clock):
        await settings(daily, auto_enabled=False, retention_hours=720, article_days=90)
        user = message()
        channel = daily.channels["qq"]
        await authorize(channel, user, auto=False)
        preview = await channel.command(user, "retention 720 90")
        code = preview.rsplit(" ", 1)[-1].strip("。")
        assert "已更新期限" in await channel.command(user, f"confirm-retention 720 90 {code}")
        day = local_day(clock)
        await capture(directory, channel, user, clock)
        clock.advance(days=29)
        await daily.tick()
        assert await available_days(channel, user.user, 3) == [{"day": str(day), "count": 2}]
        plan = await preflight(channel, user.user, day)
        key = await queue_manual(channel, user.user, plan, "generate_only")
        await daily.tick()
        assert "数扇窗" in await channel.command(user, f"read {key}")
        assert len(fake.calls) == 1
        await channel.command(user, "off")
        assert not await channel.bot.store._rows("SELECT 1 FROM dw_material")


@pytest.mark.asyncio
async def test_auto_is_per_user_and_off_does_not_disable_manual(tmp_path):
    async with run(tmp_path) as (directory, daily, fake, clock):
        channel = daily.channels["qq"]
        left, right = message(), message(sender="88765")
        await authorize(channel, left, auto=False)
        await authorize(channel, right, auto=False)
        await channel.command(left, "delivery on")
        await auto_control(channel, left.user, True)
        day = local_day(clock)
        await capture(directory, channel, left, clock, tag="left")
        await capture(directory, channel, right, clock, tag="right")
        clock.advance(hours=7)
        await daily.tick()
        assert len(fake.calls) == 1
        await auto_control(channel, left.user, False)
        await settings(daily, auto_enabled=False)
        await grant(channel, right, "manual")
        plan = await preflight(channel, right.user, day)
        key = await queue_manual(channel, right.user, plan, "generate_and_send")
        await daily.tick()
        assert len(fake.calls) == 2
        assert await channel.bot.store._rows(
            "SELECT trigger,intent FROM dw_jobs WHERE id=?", (key,)
        ) == [("manual", "manual")]


@pytest.mark.asyncio
@pytest.mark.parametrize("forget", [False, True])
async def test_same_day_egress_marker_survives_reauthorization(tmp_path, forget):
    async with run(tmp_path) as (directory, daily, fake, clock):
        await settings(daily, auto_enabled=False)
        channel, user = daily.channels["qq"], message()
        await authorize(channel, user, auto=False)
        day = local_day(clock)
        await capture(directory, channel, user, clock, tag="before")
        clock.advance(seconds=1)
        await queue_manual(
            channel, user.user, await preflight(channel, user.user, day), "generate_only"
        )
        await daily.tick()
        if forget:
            await channel.bot.store.reset(user.user, forget=True)
        else:
            await channel.command(user, "off")
        assert not await channel.bot.store._rows("SELECT 1 FROM dw_articles")
        await authorize(channel, user, auto=False)
        await capture(directory, channel, user, clock, tag="after")
        clock.advance(seconds=1)
        await queue_manual(
            channel, user.user, await preflight(channel, user.user, day), "generate_only"
        )
        await daily.tick()
        assert len(fake.calls) == 1
        assert await channel.bot.store._rows("SELECT reason FROM dw_jobs") == [
            ("daily_attempt_already_used",)
        ]


@pytest.mark.asyncio
async def test_ilink_sdk_context_replay_wrong_account_and_waiting_then_send(tmp_path):
    async with run(tmp_path) as (directory, daily, fake, clock):
        await settings(daily, auto_enabled=False)
        channel, user = daily.channels["ilink"], message("ilink", "bot-1", "friend-private")
        await authorize(channel, user, auto=False)
        await grant(channel, user, "manual")
        await capture(directory, channel, user, clock)
        clock.advance(seconds=1)
        plan = await preflight(channel, user.user, local_day(clock))
        await queue_manual(channel, user.user, plan, "generate_and_send")
        await daily.tick()
        assert len(fake.calls) == 1
        app = create_app(directory, {"qq": "q" * 32, "ilink": "w" * 32})
        async with httpx.AsyncClient(
            transport=httpx.ASGITransport(app=app),
            base_url="http://127.0.0.1",
            headers={"Authorization": "Bearer " + "w" * 32},
        ) as http:
            adapter = RemoteChannel(http, "ilink")
            directory.route("ilink").heartbeat(
                "ilink",
                True,
                AdapterReport(
                    instance=adapter.instance,
                    version="development",
                    accounts=2,
                    bindings=2,
                ),
            )
            cache = ContextCache(user.account, user.sender, clock=clock)
            other_cache = ContextCache("bot-2", user.sender, clock=clock)
            cache.online = other_cache.online = True
            raw = SimpleNamespace(
                create_time_ms=int(clock() * 1000),
                to_user_id=user.account,
                context_token="fixture-only",
            )
            invocations = []

            def send(peer, text, token):
                invocations.append((peer, text, token))
                if len(invocations) == 1:
                    raise APIError(errcode=-14)

            sdk = SimpleNamespace(send_text=send)

            async def push(peer, text, witness):
                await cache.proactive(sdk, peer, text, witness)

            await adapter.daily_delivery(user.account, {}, push)
            assert await channel.bot.store._rows("SELECT status FROM dw_jobs") == [
                ("waiting_context",)
            ]
            other_cache.observe(raw, user)
            assert not other_cache.fresh()
            cache.observe(raw, user)
            initial = cache.fresh()
            cache.observe(raw, user)
            assert cache.fresh() == initial
            await adapter.daily_delivery("bot-2", initial, push)
            assert not invocations
            approved = await adapter.daily_contexts(user.account, initial)
            await adapter.daily_delivery(user.account, approved, push)
            assert await channel.bot.store._rows("SELECT status FROM dw_jobs") == [
                ("waiting_limit",)
            ]
            assert not cache.fresh()
            clock.advance(seconds=31)
            raw.create_time_ms = int(clock() * 1000)
            cache.observe(raw, user.model_copy(update={"message_id": "new"}))
            await adapter.daily_delivery(user.account, cache.fresh(), push)
            assert len(invocations) == 2
            assert await channel.bot.store._rows("SELECT status FROM dw_jobs") == [("delivered",)]
            await channel.command(user, "manual off")
            before = cache.fresh()
            cache.revoked(before, await adapter.daily_contexts(user.account, before))
            assert not cache.fresh()
            assert len(fake.calls) == 1


@pytest.mark.asyncio
@pytest.mark.parametrize("fault", [None, "redirect", "timeout"])
async def test_chinese_kimi_one_attempt_and_fx(monkeypatch, fault):
    sent = []

    def receive(request):
        sent.append(request)
        if fault == "timeout":
            raise httpx.ReadTimeout("synthetic")
        if fault == "redirect":
            return httpx.Response(307, headers={"Location": "https://invalid.example"})
        return httpx.Response(
            200,
            json={
                "id": "fixture",
                "created": 1,
                "object": "chat.completion",
                "model": "kimi-k3.1-pro",
                "choices": [
                    {
                        "index": 0,
                        "finish_reason": "stop",
                        "message": {"role": "assistant", "content": "{}"},
                    }
                ],
                "usage": {"prompt_tokens": 800, "completion_tokens": 40, "total_tokens": 840},
            },
        )

    monkeypatch.setattr(httpx, "AsyncHTTPTransport", lambda **kw: httpx.MockTransport(receive))
    config = Settings(
        _env_file=None,
        kimi_base_url="https://api.moonshot.cn/v1",
        kimi_api_key="synthetic",
        kimi_api_flavor="compatible",
        kimi_compatible_json_mode=True,
        kimi_reasoning_effort="low",
        kimi_input_price_micros_per_million=5_000_000,
        kimi_output_price_micros_per_million=15_000_000,
        kimi_cached_input_price_micros_per_million=500_000,
        kimi_cache_write_price_micros_per_million=5_000_000,
        daily_writing_fx_usd_per_cny_ppm=150_000,
        daily_writing_fx_basis="synthetic",
        daily_writing_fx_valid_until=datetime.now(timezone.utc) + timedelta(days=1),
    )
    async with WritingProvider(config).open(DailySettings(currency="CNY")) as (profile, model):
        assert profile.currency == "CNY" and profile.system_cost(7) == 2
        if fault:
            with pytest.raises(ModelUnavailable):
                await model.complete(
                    [{"role": "user", "content": "合成"}], max_tokens=1800, json_mode=True
                )
        else:
            await model.complete(
                [{"role": "user", "content": "合成"}], max_tokens=1800, json_mode=True
            )
        with pytest.raises(ModelUnavailable):
            await model.complete(
                [{"role": "user", "content": "合成"}], max_tokens=1800, json_mode=True
            )
    assert len(sent) == 1
    assert str(sent[0].url) == "https://api.moonshot.cn/v1/chat/completions"
    assert json.loads(sent[0].content)["max_tokens"] == 2568


@pytest.mark.asyncio
async def test_native_and_usd_ledger_are_distinct(tmp_path):
    async with run(tmp_path) as (directory, daily, fake, clock):
        fake.profile = replace(fake.profile, currency="CNY", fx_ppm=150_000, fx_basis="offline")
        await settings(daily, currency="CNY", auto_enabled=False)
        channel, user = daily.channels["qq"], message()
        await authorize(channel, user, auto=False)
        await capture(directory, channel, user, clock)
        clock.advance(seconds=1)
        await queue_manual(
            channel,
            user.user,
            await preflight(channel, user.user, local_day(clock)),
            "generate_only",
        )
        await daily.tick()
        assert len(fake.calls) == 1
        [(currency, native, system, basis)] = await daily.control.store._rows(
            "SELECT currency,actual,system_actual,fx_basis FROM dw_usage"
        )
        assert (currency, native, system, basis) == ("CNY", 80, 12, "offline")
        assert (
            await channel.bot.store._rows("SELECT cost FROM model_daily WHERE scope='global'")
        ) == [(12,)]
