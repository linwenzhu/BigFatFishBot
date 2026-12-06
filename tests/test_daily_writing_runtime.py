from contextlib import AsyncExitStack, asynccontextmanager
from datetime import date, datetime, timedelta, timezone

import pytest
from test_unified_core_v2 import SyntheticModel, provision

from bigfatfish.daily_writing.provider import WritingProfile
from bigfatfish.daily_writing.runtime import DailyRuntime
from bigfatfish.daily_writing.settings import DailySettings
from bigfatfish.daily_writing.storage import ROLE, window
from bigfatfish.messages import Message
from bigfatfish.model import Completion, ModelRates
from bigfatfish.store import Store
from bigfatfish.unified.directory import CoreDirectory
from bigfatfish.unified.service import CoreService


class FakeProvider:
    approved = True
    profile = WritingProfile(
        "kimi",
        "test-key",
        "kimi@test",
        "https://example.invalid",
        "fake-kimi",
        ModelRates(2_000_000, 4_000_000),
        2568,
        1,
    )

    def __init__(self):
        self.calls = []
        self.usage = 20
        self.hook = None

    @asynccontextmanager
    async def open(self, config):
        yield self.profile, self

    async def complete(self, messages, **kwargs):
        self.calls.append((messages, kwargs))
        if self.hook:
            await self.hook()
        return Completion(
            '{"title":"晚灯","genre":"随笔","fiction_mode":"mixed","body":"数扇窗的灯，不急着走。"}',
            prompt_tokens=self.usage,
            completion_tokens=10,
            model_version=self.profile.model_id,
        )


class ChatFixture(SyntheticModel):
    rates = ModelRates(100, 100)

    async def complete(self, messages, **options):
        self.calls.append(messages)
        text = "知道啦。"
        if options.get("json_mode"):
            text = '{"reply":"知道啦。"}'
        return Completion(text, 30, 6)


class Clock:
    now = datetime(2026, 12, 5, 10, tzinfo=timezone.utc).timestamp()

    def __call__(self):
        return self.now

    def advance(self, **kwargs):
        self.now += timedelta(**kwargs).total_seconds()


async def no_send(*args):
    raise AssertionError("fake message must not reach transport")


def message(channel="qq", account="500000", sender="12345"):
    return Message(
        channel=channel, account=account, sender=sender, message_id="one", text="", reply=no_send
    )


@asynccontextmanager
async def run(tmp_path, enabled=True):
    settings = provision(tmp_path).model_copy(update={"global_daily_cost_micros": 1_000_000})
    async with AsyncExitStack() as stack:
        services = {
            channel: CoreService(
                settings,
                await stack.enter_async_context(Store.open(tmp_path / f"{channel}.db")),
                ChatFixture(),
            )
            for channel in ("qq", "ilink")
        }
        directory = CoreDirectory(services)
        await directory.activate((1000, 1_000_000, 1_000_000))
        clock, fake = Clock(), FakeProvider()
        daily = directory.daily = DailyRuntime(directory, provider=fake, clock=clock)
        if enabled:
            await daily.control.configure(
                0,
                DailySettings(
                    enabled=True,
                    auto_enabled=True,
                    per_article=100_000,
                    per_user=100_000,
                    daily_budget=200_000,
                    daily_requests=10,
                    delivery=True,
                    channels={"qq", "ilink"},
                ),
            )
        try:
            yield directory, daily, fake, clock
        finally:
            await directory.close()


async def provision_user(channel, user):
    store = channel.bot.store
    await store.register(user.user)
    await store.set_state(user.user, "allowed")
    await store._write("UPDATE users SET consent=1 WHERE id=?", (user.user,))
    await store._write("INSERT OR IGNORE INTO persona_grants VALUES(?,?)", (user.user, ROLE))
    await store.select_persona(user.user, ROLE)


async def grant_auto(channel, user):
    from bigfatfish.daily_writing.planning import auto_control

    assert "已同意" in await channel.command(user, "delivery on")
    await auto_control(channel, user.user, True)


async def authorize(channel, user, *, model=True, auto=True):
    await provision_user(channel, user)
    notice = await channel.command(user, "on")
    code = notice.rsplit(" ", 1)[-1].strip("。")
    assert "已同意每日文学创作" in await channel.command(user, f"confirm {code}")
    if model:
        notice = await channel.command(user, "model")
        code = notice.rsplit(" ", 1)[-1].strip("。")
        assert "已同意该模型" in await channel.command(user, f"confirm-model {code}")
        if auto:
            await grant_auto(channel, user)


async def capture(directory, channel, user, clock, count=1, tag=""):
    journal = directory.route(user.channel).journal
    role = await channel.permitted(user.user)
    for i in range(count):
        clock.advance(seconds=1)
        inserted = await journal.insert(
            user.channel,
            user.user,
            f"fp-{tag}{i}",
            f"hash-{tag}{i}",
            f"合成聊天 {tag}{i}",
        )
        key = inserted[0]
        await journal.store._write("UPDATE inbound_tasks SET created=? WHERE id=?", (clock(), key))
        await journal.begin([key], ROLE, daily=await channel.capture_args(user, role))
        await journal.propose(key, {"version": role.version})
        parts = await journal.stage(key, [f"收到 {i}", "未知部分"])
        for (part, *_), outcome in zip(parts, ("accepted", "unknown"), strict=True):
            await journal.transition(part, "ready", "sending")
            assert await journal.transition(
                part, "sending", outcome, daily=await channel.receipt_args()
            )
            assert not await journal.transition(
                part, "sending", outcome, daily=await channel.receipt_args()
            )
        await journal.finish(key, "unknown")


def test_day_bounds_dst():
    for day, hours in ((date(2026, 3, 8), 23), (date(2026, 11, 1), 25)):
        start, end = window("America/New_York", day)
        assert end - start == hours * 3600


@pytest.mark.asyncio
async def test_daily_authorization_and_archive(tmp_path):
    async with run(tmp_path) as (directory, daily, fake, clock):
        user = message()
        channel = daily.channels["qq"]
        await authorize(channel, user)
        await capture(directory, channel, user, clock, 31)
        store = channel.bot.store
        await store._write("UPDATE inbound_tasks SET payload=NULL")
        await store._write("UPDATE outbound_parts SET body=NULL")
        assert (await store._rows("SELECT count(*) FROM dw_material"))[0][0] == 62
        clock.advance(hours=7)
        key = await daily.schedule(channel, user.user)
        assert len(fake.calls) == 1, await store._rows("SELECT status,reason FROM dw_jobs")
        prompt, options = fake.calls[0]
        assert "合成聊天 30" in prompt[-1]["content"]
        assert "未知部分" not in prompt[-1]["content"]
        assert "山岭折纸秘密" not in str(prompt)
        assert options == {"max_tokens": 1800, "json_mode": True}
        assert await daily.schedule(channel, user.user, manual=True) == key
        assert len(fake.calls) == 1, await store._rows("SELECT status,reason FROM dw_jobs")
        assert "数扇窗的灯" in await channel.command(user, f"read {key}")
        assert "没有找到" in await channel.command(
            message(sender="500001"), f"read {key}"
        ) or not await channel.subscription(message(sender="500001").user)
        assert await store._rows("SELECT 1 FROM dw_material")
        await store.retract_model_consent(user.user, "kimi@test")
        assert not await store._rows("SELECT * FROM dw_articles")


@pytest.mark.asyncio
@pytest.mark.parametrize(
    "case", ["no_model", "no_material", "no_budget", "withdrawal", "missing_usage"]
)
async def test_daily_fail_closed(tmp_path, case):
    async with run(tmp_path) as (directory, daily, fake, clock):
        user = message()
        channel = daily.channels["qq"]
        await authorize(channel, user, model=case != "no_model")
        if case != "no_material":
            await capture(directory, channel, user, clock)
        if case == "no_budget":
            rev, config = await daily.control.config()
            await daily.control.configure(rev, config.model_copy(update={"daily_budget": 0}))
        if case == "withdrawal":

            async def withdraw():
                await channel.storage.disable(user.user)

            fake.hook = withdraw
        if case == "missing_usage":
            fake.usage = 0
        clock.advance(hours=7)
        key = await daily.schedule(channel, user.user)
        assert len(fake.calls) == int(case in {"withdrawal", "missing_usage"})
        assert not await channel.bot.store._rows("SELECT * FROM dw_articles")
        if key and case != "withdrawal":
            assert await daily.schedule(channel, user.user) == key
            assert len(fake.calls) == int(case == "missing_usage")


@pytest.mark.asyncio
@pytest.mark.parametrize("outcome", ["accepted", "rejected", "unknown", "lost_receipt", "withdraw"])
async def test_qq_outbox_http(tmp_path, outcome):
    import httpx

    from bigfatfish.unified.api import create_app
    from bigfatfish.unified.service import AdapterReport

    async with run(tmp_path) as (directory, daily, fake, clock):
        user = message()
        wx = message("ilink")
        channel = daily.channels["qq"]
        await authorize(channel, user)
        await authorize(daily.channels["ilink"], wx)
        await channel.command(user, "delivery on")
        await capture(directory, channel, user, clock)
        await capture(directory, daily.channels["ilink"], wx, clock)
        clock.advance(hours=7)
        await daily.tick()
        assert len(fake.calls) == 2
        await daily.tick()
        assert len(fake.calls) == 2
        app = create_app(directory, {"qq": "q" * 32, "ilink": "w" * 32})
        instance = "a" * 32
        service = directory.route("qq")
        service.heartbeat(
            "qq",
            True,
            AdapterReport(instance=instance, version="development", accounts=1, bindings=1),
        )
        async with httpx.AsyncClient(
            transport=httpx.ASGITransport(app=app),
            base_url="http://127.0.0.1",
            headers={"Authorization": "Bearer " + "q" * 32},
        ) as client:

            async def post(op, data=None, **kwargs):
                return await client.post("/v2/channel/daily/" + op, json=data or auth, **kwargs)

            auth = {"account": user.account, "instance": instance}
            assert (
                await post("claim", headers={"Authorization": "Bearer " + "w" * 32})
            ).status_code == 204
            assert (await post("claim", {**auth, "account": "88646"})).status_code == 204
            claim = (await post("claim")).json()
            assert claim["kind"] == "daily_writing"
            assert (await post("claim")).status_code == 204
            auth.update(part=claim["id"], lease=claim["lease"])
            if outcome == "withdraw":
                await channel.command(user, "delivery off")
                assert (await post("authorize")).status_code == 204
                return
            packet = (await post("authorize")).json()
            assert packet["sender"] == user.sender
            assert "文学创作" in packet["text"]
            assert (await post("authorize")).status_code == 204
            if outcome != "lost_receipt":
                for _ in range(2):
                    assert (await post("receipt", {**auth, "outcome": outcome})).status_code == 204
            clock.advance(seconds=91)
            await daily.tick()
            result = await post("claim", {"account": user.account, "instance": instance})
            if outcome == "rejected":
                assert result.json()["id"] == claim["id"]
            else:
                assert result.status_code == 204
            assert len(fake.calls) == 2
            if outcome == "lost_receipt":
                assert await channel.bot.store._rows("SELECT outcome FROM dw_parts") == [
                    ("unknown",)
                ]


@pytest.mark.asyncio
async def test_reset_and_forget(tmp_path):
    async with run(tmp_path) as (directory, daily, fake, clock):
        user = message()
        channel = daily.channels["qq"]
        await authorize(channel, user)
        await capture(directory, channel, user, clock)
        clock.advance(hours=7)
        key = await daily.schedule(channel, user.user)
        store = channel.bot.store
        async with store.transaction():
            await store.bump_generation(user.user)
        assert "数扇窗" in await channel.command(user, f"read {key}")
        await store.reset(user.user, forget=True)
        assert not await store._rows("SELECT * FROM dw_subscriptions")
        assert not await store._rows("SELECT * FROM dw_articles")


@pytest.mark.asyncio
async def test_admin_config_auth_and_metadata(tmp_path):
    import httpx

    from bigfatfish.unified.api import create_app

    async with run(tmp_path) as (directory, daily, fake, clock):
        user = message()
        await authorize(daily.channels["qq"], user)
        key = "writing-admin-isolated-fixture1234567890".replace("-", "")
        key += "a" * 12
        app = create_app(directory, {"qq": "q" * 32, "ilink": "w" * 32}, admin_key=key)
        origin = "http://127.0.0.1:8810"
        async with httpx.AsyncClient(
            transport=httpx.ASGITransport(app=app), base_url=origin
        ) as client:
            path = "/v2/admin/daily-writing"
            assert (await client.get(path)).status_code == 401
            logged = await client.post(
                "/v2/admin/login", json={"credential": key}, headers={"Origin": origin}
            )
            csrf = {"Origin": origin, "X-CSRF-Token": logged.json()["csrf"]}
            view = (await client.get(path)).json()
            (entry,) = view["entries"]
            assert user.user not in str(view) and user.sender not in str(view)
            assert entry["model_since"] is not None
            edit = {"revision": view["revision"], "config": {**view["config"], "history": 2}}
            assert (await client.post(path + "/config", json=edit)).status_code == 403
            assert (await client.post(path + "/config", json=edit, headers=csrf)).status_code == 200
            assert (await client.post(path + "/config", json=edit, headers=csrf)).status_code == 409
            assert (await client.get(path)).json()["config"]["history"] == 2
            operation = {"action": "disable", "channel": "qq", "user": entry["user"]}
            assert (
                await client.post(path + "/operation", json=operation, headers=csrf)
            ).status_code == 409
            ok = await client.post(path + "/confirm", json=operation, headers=csrf)
            assert (
                await client.post(path + "/operation", json=operation | ok.json(), headers=csrf)
            ).status_code == 200
            assert not (await client.get(path)).json()["entries"]
            assert not fake.calls


@pytest.mark.asyncio
async def test_real_inbound_and_receipt_path(tmp_path, monkeypatch):
    import asyncio
    from types import SimpleNamespace

    import httpx

    from bigfatfish.unified import journal
    from bigfatfish.unified.api import create_app
    from bigfatfish.unified.channel import RemoteChannel

    async with run(tmp_path) as (directory, daily, fake, clock):
        user = message()
        channel = daily.channels["qq"]
        await provision_user(channel, user)
        monkeypatch.setattr(journal, "time", SimpleNamespace(time=clock))
        app = create_app(directory, {"qq": "q" * 32, "ilink": "w" * 32})
        delivery = []

        async def reply(text, _index):
            delivery.append(text)

        async with httpx.AsyncClient(
            transport=httpx.ASGITransport(app=app),
            base_url="http://127.0.0.1",
            headers={"Authorization": "Bearer " + "q" * 32},
        ) as http:
            adapter = RemoteChannel(http, "qq", poll_seconds=0.002)

            async def say(text, i):
                clock.advance(seconds=1)
                before = len(delivery)
                sent = await adapter.submit(
                    user.model_copy(
                        update={
                            "text": text,
                            "message_id": str(i),
                            "reply": reply,
                        }
                    )
                )
                await asyncio.wait_for(sent, 3)
                for _ in range(50):
                    if len(delivery) > before:
                        break
                    await asyncio.sleep(0.002)
                assert len(delivery) > before
                return delivery[-1]

            notice = await say("/daily-writing on", 0)
            await say("/daily-writing confirm " + notice.rsplit(" ", 1)[-1].strip("。"), 1)
            notice = await say("/daily-writing model", 2)
            await say("/daily-writing confirm-model " + notice.rsplit(" ", 1)[-1].strip("。"), 3)
            await say("/daily-writing delivery on", 4)
            await grant_auto(channel, user)
            for i in range(5, 36):
                await say("第一班列车。" if i == 5 else f"第{i}次。", i)
            assert not fake.calls
            assert "知道啦。" in delivery
            store = channel.bot.store
            await store._write("UPDATE inbound_tasks SET payload=NULL")
            assert (await store._rows("SELECT count(*) FROM dw_material WHERE side='user'")) == [
                (31,)
            ]
            assert not [
                body
                for (body,) in await store._rows("SELECT body FROM dw_material")
                if body.startswith("/")
            ]
            clock.advance(hours=7)
            await daily.tick()
            assert len(fake.calls) == 1, await store._rows("SELECT reason FROM dw_jobs")
            (work,) = await store._rows("SELECT id FROM dw_articles")
            assert "数扇窗" in await say(f"/daily-writing read {work[0]}", 37)
            assert not await store._rows("SELECT 1 FROM turns WHERE answer LIKE '%数扇窗%'")
            await adapter.close()


@pytest.mark.asyncio
async def test_interrupted_request_blocks_more_spending_and_is_never_replayed(tmp_path):
    async with run(tmp_path) as (directory, daily, fake, clock):
        import asyncio

        qq, wx = message(), message("ilink")
        for user in (qq, wx):
            channel = daily.channels[user.channel]
            await authorize(channel, user)
            await capture(directory, channel, user, clock)
        clock.advance(hours=7)

        async def interrupted():
            raise asyncio.CancelledError

        fake.hook = interrupted
        with pytest.raises(asyncio.CancelledError):
            await daily.schedule(daily.channels["qq"], qq.user)
        assert await daily.channels["qq"].bot.store._rows("SELECT status FROM dw_jobs") == [
            ("unknown",)
        ]
        another = directory.daily = DailyRuntime(directory, provider=fake, clock=clock)
        await another.tick()
        assert len(fake.calls) == 1
        assert await another.channels["ilink"].bot.store._rows("SELECT reason FROM dw_jobs") == [
            ("budget_denied",)
        ]


@pytest.mark.asyncio
@pytest.mark.parametrize("status", [200, 307, 429])
async def test_production_connector_mock_transport(monkeypatch, status):
    import json

    import httpx

    from bigfatfish.daily_writing.provider import WritingProvider
    from bigfatfish.model import ModelUnavailable
    from bigfatfish.settings import Settings

    outbound = []

    def receive(request):
        outbound.append(request)
        if status != 200:
            return httpx.Response(status, headers={"Location": "https://invalid.example"})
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
                        "message": {
                            "role": "assistant",
                            "content": "{}",
                        },
                    }
                ],
                "usage": {"prompt_tokens": 800, "completion_tokens": 40, "total_tokens": 840},
            },
        )

    monkeypatch.setattr(httpx, "AsyncHTTPTransport", lambda **kwargs: httpx.MockTransport(receive))
    settings = Settings(_env_file=None, kimi_api_key="offline-placeholder")
    async with WritingProvider(settings).open(DailySettings()) as (_, model):
        args = ([{"role": "user", "content": "合成内容"}],)
        if status == 200:
            await model.complete(*args, max_tokens=1800, json_mode=True)
        else:
            with pytest.raises(ModelUnavailable):
                await model.complete(*args, max_tokens=1800, json_mode=True)
        with pytest.raises(ModelUnavailable):
            await model.complete(*args, max_tokens=1800, json_mode=True)
    (sent,) = outbound
    payload = json.loads(sent.content)
    assert payload["max_completion_tokens"] == 2568
    assert "tools" not in payload and payload["response_format"]["type"] == "json_object"


@pytest.mark.asyncio
async def test_multipart_recovery_keeps_the_confirmed_prefix(tmp_path):
    import asyncio

    from bigfatfish.daily_writing.delivery import Claim, Confirmation, Part
    from bigfatfish.unified.service import AdapterReport

    async with run(tmp_path) as (directory, daily, fake, clock):
        qq = message()
        channel = daily.channels["qq"]
        revision, config = await daily.control.config()
        await daily.control.configure(revision, config.model_copy(update={"part_bytes": 256}))
        await authorize(channel, qq)
        await channel.command(qq, "delivery on")
        await capture(directory, channel, qq, clock)
        clock.advance(hours=7)
        await daily.tick()
        store = channel.bot.store
        await store._write("UPDATE dw_articles SET body=?", ("离线文学片段。\n" * 70,))
        instance = "a" * 32
        report = AdapterReport(instance=instance, version="development", accounts=1, bindings=1)
        directory.route("qq").heartbeat("qq", True, report)
        outbox = daily.outbox
        owner = Claim(account=qq.account, instance=instance)
        claims = await asyncio.gather(outbox.claim(owner), outbox.claim(owner))
        (first,) = [entry for entry in claims if entry]
        assert first["index"] == 0
        identity = dict(
            account=qq.account, instance=instance, part=first["id"], lease=first["lease"]
        )
        packet = await outbox.authorize(Part(**identity))
        assert packet["text"].startswith("[1/")
        assert len(packet["text"].encode()) <= 256
        assert await outbox.receipt(Confirmation(**identity, outcome="accepted"))
        second = await outbox.claim(owner)
        assert second["index"] == 1
        assert await outbox.authorize(
            Part(account=qq.account, instance=instance, part=second["id"], lease=second["lease"])
        )
        clock.advance(seconds=91)
        restarted = directory.daily = DailyRuntime(directory, provider=fake, clock=clock)
        await restarted.tick()
        assert await restarted.outbox.claim(owner) is None
        outcomes = await store._rows("SELECT outcome FROM dw_parts ORDER BY position")
        assert outcomes[:2] == [("accepted",), ("unknown",)]
        assert all(outcome == ("ready",) for outcome in outcomes[2:])
        assert await store._rows("SELECT status,reason FROM dw_jobs") == [
            ("partial", "delivery_unknown")
        ]
        assert len(fake.calls) == 1
