import json
from dataclasses import replace
from datetime import datetime, timedelta, timezone
from types import SimpleNamespace
from zoneinfo import ZoneInfo

import httpx
import pytest
from openilink.errors import APIError
from test_daily_writing_runtime import authorize, capture, message, run

from bigfatfish.channels.ilink_context import ContextCache
from bigfatfish.daily_writing.planning import auto_control, available_days, preflight, queue_manual
from bigfatfish.daily_writing.provider import WritingProvider
from bigfatfish.daily_writing.settings import DailySettings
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
            await cache.reply(
                SimpleNamespace(send_text=lambda *_: None),
                user.sender,
                "normal reply",
                raw.context_token,
            )
            clock.advance(seconds=1)
            await adapter.daily_delivery(user.account, approved, push)
            assert not invocations
            assert await channel.bot.store._rows("SELECT status FROM dw_jobs") == [
                ("waiting_cooldown",)
            ]
            assert await channel.bot.store._rows("SELECT outcome,attempts FROM dw_parts") == [
                ("waiting_cooldown", 0)
            ]
            clock.advance(seconds=8)
            await adapter.daily_delivery(user.account, approved, push)
            assert not invocations
            assert cache.fresh() == approved
            clock.advance(seconds=1)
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


async def test_global_budget_denial_does_not_consume_writing_day(tmp_path):
    async with run(tmp_path) as (directory, daily, fake, clock):
        await settings(daily, auto_enabled=False)
        channel, user = daily.channels["qq"], message()
        await authorize(channel, user, auto=False)
        await capture(directory, channel, user, clock)
        clock.advance(seconds=1)
        day = local_day(clock)
        job = await queue_manual(
            channel, user.user, await preflight(channel, user.user, day), "generate_only"
        )
        shared = channel.bot.budget.global_budget
        shared.limits = (1, *shared.limits[1:])
        other = daily.channels["ilink"].bot.store
        assert await other.reserve_model(
            str(day),
            "temporary",
            50,
            10,
            shared.limits,
            (1, 1000),
            str(day),
            meter=("temporary-hold", "default", "fake", "fake", "fake"),
        )
        await daily.tick()
        assert not fake.calls
        assert not await channel.bot.store._rows("SELECT 1 FROM dw_once")
        assert await channel.bot.store._rows("SELECT status FROM dw_jobs") == [
            ("retriable_pre_egress",)
        ]
        assert await other.release_model_hold("temporary-hold")
        plan = await preflight(channel, user.user, day)
        assert plan["retry_job"] == job and not plan["reason"]
        assert await queue_manual(channel, user.user, plan, "generate_only") == job
        await daily.tick()
        assert len(fake.calls) == 1
        assert await channel.bot.store._rows("SELECT status FROM dw_jobs WHERE id=?", (job,)) == [
            ("generated",)
        ]


async def test_preview_quotes_the_prepared_prompt_and_freezes_provenance(tmp_path):
    from bigfatfish.daily_writing.context import canonical
    from bigfatfish.daily_writing.skill import digest

    async with run(tmp_path) as (directory, daily, fake, clock):
        await settings(daily, auto_enabled=False)
        channel, user = daily.channels["qq"], message()
        await authorize(channel, user, auto=False)
        await capture(directory, channel, user, clock)
        clock.advance(seconds=1)
        day = local_day(clock)
        small = await preflight(channel, user.user, day)
        store = channel.bot.store
        source = (
            await store._rows(
                "SELECT generation,consent,stamp,version,expires FROM dw_material LIMIT 1"
            )
        )[0]
        generation, consent, stamp, version, expiry = source
        async with store.transaction():
            await store.db.executemany(
                "INSERT INTO dw_material VALUES (?,?,?,?,?,?,?,?,?,0)",
                [
                    (
                        f"u:extra-{i:03}",
                        user.user,
                        generation,
                        consent,
                        version,
                        stamp,
                        "user",
                        f"她看了看第{i}张明信片。" * 16,
                        expiry,
                    )
                    for i in range(322)
                ],
            )
        large = await preflight(channel, user.user, day)
        assert large["count"] == 324
        assert large["quote"]["input_tokens"] > small["quote"]["input_tokens"]
        assert large["quote"]["native"] > small["quote"]["native"]
        assert large["included"] + large["omitted"] == 324 and large["omitted"] > 0
        assert not large["reason"]
        await queue_manual(channel, user.user, large, "generate_only")
        await daily.tick()
        (call,) = fake.calls
        assert digest(canonical(call[0]).encode()) == large["prompt_hash"]
        assert "writing_persona_version" in call[0][1]["content"]
