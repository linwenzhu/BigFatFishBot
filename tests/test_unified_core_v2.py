import asyncio
import itertools
import json
from pathlib import Path

import httpx
import pytest
from aiohttp import web
from aiohttp.test_utils import TestServer
from openilink import Client

from bigfatfish.channels import ilink, onebot
from bigfatfish.model import Completion
from bigfatfish.settings import Settings
from bigfatfish.store import Store, fingerprint
from bigfatfish.unified.api import create_app
from bigfatfish.unified.channel import RemoteChannel
from bigfatfish.unified.cli import state_directory
from bigfatfish.unified.service import CoreService

ROOT = Path(__file__).resolve().parents[1]
QQ = "q" * 32
WX = "w" * 32
BOT = 500000
ADMIN = 98701
FRIEND = 98702


class SyntheticModel:
    name = "synthetic-v2"

    def __init__(self):
        self.calls = []

    async def complete(self, messages, **options):
        self.calls.append(messages)
        text = "合成回应 " + messages[-1]["content"]
        if options.get("json_mode"):
            text = json.dumps({"reply": text}, ensure_ascii=False)
        return Completion(text, 30, 6)


def client(service, token):
    return httpx.AsyncClient(
        transport=httpx.ASGITransport(app=create_app(service, {"ilink": WX, "qq": QQ})),
        base_url="http://127.0.0.1:8810",
        headers={"Authorization": f"Bearer {token}"},
    )


def actor(channel, account, sender):
    return fingerprint(channel, str(account), str(sender))[:32]


def provision(tmp):
    roles = tmp / "roles"
    roles.mkdir()
    private = tmp / "plot"
    private.mkdir(mode=0o700)
    for path in (
        ROOT / "characters/taffy/ace_taffy.json",
        ROOT / "characters/vera/shen_jianwei.json",
    ):
        (roles / path.name).write_bytes(path.read_bytes())
    vault = private / "shen_jianwei.json"
    vault.write_text(
        '{"persona":"shen_jianwei","clues":{"key":{"text":"灰色灯笼"}}'
        ',"secrets":{"hidden":{"fact":"山岭折纸秘密","requires":["key"]}}}'
    )
    vault.chmod(0o600)
    return Settings(
        _env_file=None,
        data_dir=tmp,
        persona_dir=roles,
        plot_dir=private,
        admin_ids={actor("qq", BOT, ADMIN)},
        merge_seconds=0,
        user_per_minute=120,
        agent_tools_enabled=False,
    )


def envelope(text, *, key="message-1", sender=FRIEND):
    return {"account": str(BOT), "sender": str(sender), "message_id": key, "text": text}


class FakeGateway:
    def __init__(self):
        self.socket = None
        self.ready = asyncio.Event()
        self.replies = asyncio.Queue()
        self.outbound = []
        self.connections = 0

    async def endpoint(self, request):
        if request.headers.get("Authorization") != "Bearer synthetic-onebot":
            raise web.HTTPUnauthorized()
        socket = web.WebSocketResponse()
        await socket.prepare(request)
        self.socket = socket
        self.connections += 1
        async for msg in socket:
            call = msg.json()
            action = call["action"]
            data = None
            if action == "get_login_info":
                data = {"user_id": BOT}
            elif action == "get_status":
                data = {"online": True}
                self.ready.set()
            else:
                assert action == "send_private_msg"
                body = call["params"]
                recipient = body["user_id"]
                content = body["message"][0]["data"]["text"]
                self.outbound.append((recipient, content))
                await self.replies.put((recipient, content))
                data = {"message_id": len(self.outbound)}
            await socket.send_json(
                {"echo": call["echo"], "status": "ok", "retcode": 0, "data": data}
            )
        return socket

    async def send(self, sender, text, number, **changes):
        await self.socket.send_json(
            {
                "post_type": "message",
                "message_type": "private",
                "sub_type": "friend",
                "self_id": BOT,
                "user_id": sender,
                "message_id": number,
                "message": [{"type": "text", "data": {"text": text}}],
            }
            | changes
        )

    async def reply(self):
        return await asyncio.wait_for(self.replies.get(), 4)


async def test_two_channels_personas_and_memory_through_the_shared_core(tmp_path):
    settings = provision(tmp_path)
    model = SyntheticModel()
    gateway = FakeGateway()
    app = web.Application()
    app.router.add_get("/", gateway.endpoint)
    db = tmp_path / "bot.sqlite3"
    ids = itertools.count(1)
    async with Store.open(db) as store, TestServer(app) as upstream:
        core = CoreService(settings, store, model, receipt_seconds=2)
        async with client(core, QQ) as qq, client(core, WX) as wx:
            remote = RemoteChannel(qq, "qq", poll_seconds=0.005)
            stop = asyncio.Event()
            url = str(upstream.make_url("/").with_scheme("ws"))
            runner = asyncio.create_task(
                onebot.run(url, "synthetic-onebot", BOT, remote, stop, reconnect_seconds=0.01)
            )

            async def say(sender, message, *, key=None):
                await gateway.send(sender, message, next(ids) if key is None else key)
                peer, answer = await gateway.reply()
                assert peer == sender
                return answer

            try:
                await asyncio.wait_for(gateway.ready.wait(), 3)
                friend = actor("qq", BOT, FRIEND)
                admin = actor("qq", BOT, ADMIN)
                assert friend in await say(FRIEND, "/status")
                assert "已批准" in await say(ADMIN, f"/allow {friend}")
                for peer in (ADMIN, FRIEND):
                    assert "AI 生成" in await say(peer, "/consent")
                    assert "已记录同意" in await say(peer, "/consent")
                assert "管理员" in await say(FRIEND, f"/persona-admin grant ace_taffy {friend}")
                assert "ace_taffy" not in await say(FRIEND, "/personas")
                assert "权限已更新" in await say(ADMIN, f"/persona-admin grant ace_taffy {friend}")
                assert "权限已更新" in await say(
                    ADMIN, f"/persona-admin grant shen_jianwei {admin}"
                )
                assert "已切换" in await say(FRIEND, "/persona ace_taffy")
                assert "已切换" in await say(ADMIN, "/persona shen_jianwei")
                assert "已记" in await say(FRIEND, "/remember 代号=海盐苏打")
                assert "海盐苏打" not in await say(ADMIN, "/memories")
                await gateway.send(FRIEND, "蓝色纸风车", 201)
                await gateway.send(ADMIN, "紫色小圆伞", 202)
                assert dict([await gateway.reply(), await gateway.reply()]) == {
                    FRIEND: "合成回应 蓝色纸风车",
                    ADMIN: "合成回应 紫色小圆伞",
                }
                before = len(model.calls)
                await gateway.send(FRIEND, "蓝色纸风车", 201)
                await gateway.send(FRIEND, "群聊拒绝", 203, message_type="group")
                await gateway.send(FRIEND, "临时会话拒绝", 204, sub_type="group")
                await gateway.send(BOT, "自发消息拒绝", 205)
                assert "海盐苏打" in await say(FRIEND, "/memories")
                assert len(model.calls) == before
                assert "已切换" in await say(FRIEND, "/persona default")
                assert "海盐苏打" not in await say(FRIEND, "/memories")
                assert "已切换" in await say(FRIEND, "/persona ace_taffy")
                assert "海盐苏打" in await say(FRIEND, "/memories")

                gateway.ready.clear()
                await gateway.socket.close()
                await asyncio.wait_for(gateway.ready.wait(), 3)
                assert gateway.connections == 2
                await gateway.send(FRIEND, "蓝色纸风车", 201)
                assert "海盐苏打" in await say(FRIEND, "/memories")
                assert len(model.calls) == before

                sent = []
                wechat_stop = asyncio.Event()
                loop = asyncio.get_running_loop()
                calls = 0

                def simulator(request):
                    nonlocal calls
                    body = json.loads(request.content)
                    if request.url.path.endswith("sendmessage"):
                        sent.append(body["msg"])
                        loop.call_soon_threadsafe(wechat_stop.set)
                        return httpx.Response(200, json={"ret": 0, "message_id": 99})
                    calls += 1
                    data = {
                        "ret": 0,
                        "get_updates_buf": "synthetic-cursor",
                        "msgs": [],
                    }
                    if calls == 1:
                        data["msgs"] = [
                            {
                                "message_type": 1,
                                "message_id": 201,
                                "from_user_id": str(FRIEND),
                                "context_token": "synthetic-context",
                                "item_list": [{"type": 1, "text_item": {"text": "/status"}}],
                            }
                        ]
                    return httpx.Response(200, json=data)

                wbridge = RemoteChannel(wx, "ilink", poll_seconds=0.005)
                checkpoint = tmp_path / "wx-cursor"
                with httpx.Client(transport=httpx.MockTransport(simulator)) as sdk_http:
                    sdk = Client(token="synthetic", http_doer=ilink.Transport(sdk_http))
                    async with asyncio.timeout(4):
                        await ilink.poll(str(BOT), sdk, checkpoint, wbridge, wechat_stop)
                await wbridge.close()
                assert checkpoint.read_text() == "synthetic-cursor"
                assert len(sent) == 1 and sent[0]["context_token"] == "synthetic-context"
                wx_actor = actor("ilink", BOT, FRIEND)
                assert wx_actor in sent[0]["item_list"][0]["text_item"]["text"]
                assert await store.user(wx_actor) == ("pending", False)
                assert await store.persona_grants(wx_actor) == set()
                assert (await store.history(friend, 3, persona_id="ace_taffy"))[-1][
                    1
                ] == "蓝色纸风车"
                assert (await store.history(admin, 3, persona_id="shen_jianwei"))[-1][
                    1
                ] == "紫色小圆伞"
                for call in model.calls:
                    packet = str(call)
                    assert not ("蓝色纸风车" in packet and "紫色小圆伞" in packet)
            finally:
                stop.set()
                await asyncio.wait_for(runner, 3)
                await remote.close()
                await core.close()

    async with Store.open(db) as reopened:
        assert await reopened.selected_persona(friend) == "ace_taffy"
        assert await reopened.selected_persona(admin) == "shen_jianwei"
        assert await reopened.history(wx_actor, 1) == []
        service = CoreService(settings, reopened, model)
        async with client(service, QQ) as qq:
            replay = await qq.post("/v2/messages", json=envelope("蓝色纸风车", key="201"))
            url = "/v2/tasks/" + replay.json()["id"]
            for _ in range(50):
                status = (await qq.get(url)).json()
                if status["state"] == "completed":
                    break
                await asyncio.sleep(0.01)
            assert status["state"] == "completed" and not status["reply_ready"]
            assert len(model.calls) == before
        await service.close()


async def test_acknowledged_parts_only_and_task_scope(tmp_path):
    settings = Settings(
        _env_file=None, data_dir=tmp_path, merge_seconds=0, agent_tools_enabled=False
    )
    user = actor("qq", BOT, FRIEND)
    async with Store.open(tmp_path / "db") as store:
        await store.register(user)
        await store.set_state(user, "allowed")
        await store.consent(user)
        service = CoreService(settings, store, SyntheticModel(), receipt_seconds=0.4)
        async with client(service, QQ) as qq, client(service, WX) as wx:
            transport = {"chunk_bytes": 16, "max_parts": 8}
            body = envelope("很长的文本，真的很长。", key="two-parts") | transport
            result = await qq.post("/v2/messages", json=body)
            assert result.status_code == 202
            job_id = result.json()["id"]
            url = "/v2/tasks/" + job_id
            assert (await qq.post("/v2/messages", json=body)).json()["id"] == job_id
            assert (await qq.post("/v2/messages", json=body | {"text": "冲突"})).status_code == 409
            assert (await wx.get(url)).status_code == 404
            assert (await wx.post(url + "/reply")).status_code == 404
            assert (await qq.get("/health")).json()["status"] == "ready"
            assert (
                await qq.post("/v2/messages", json=body, headers={"Authorization": "Bearer wrong"})
            ).status_code == 401

            async def claim():
                for _ in range(50):
                    got = await qq.post(url + "/reply")
                    if got.status_code == 200:
                        assert (await qq.post(url + "/reply")).status_code == 204
                        return got.json()
                    await asyncio.sleep(0.005)
                pytest.fail("reply did not become available")

            first = await claim()
            assert first["index"] == 0
            ok = {"reply_id": first["id"], "outcome": "accepted"}
            assert (await qq.post(url + "/receipt", json=ok)).status_code == 204
            assert (await qq.post(url + "/receipt", json=ok)).status_code == 204
            second = await claim()
            assert second["index"] == 1
            unknown = {"reply_id": second["id"], "outcome": "unknown"}
            assert (await qq.post(url + "/receipt", json=unknown)).status_code == 204
            assert (
                await qq.post(url + "/receipt", json=unknown | {"outcome": "accepted"})
            ).status_code == 409
            for _ in range(50):
                state = (await qq.get(url)).json()["state"]
                if state == "failed":
                    break
                await asyncio.sleep(0.005)
            assert state == "failed"
            assert (await store.history(user, 5))[0][2] == first["text"]
            assert (await qq.post(url + "/reply")).status_code == 204
        await service.close()


def test_v2_requires_dedicated_state_directory(tmp_path):
    production_like = tmp_path / "existing"
    production_like.mkdir(mode=0o700)
    (production_like / "bot.sqlite3").touch()
    with pytest.raises(ValueError, match="空目录"):
        state_directory(production_like, "core")
    isolated = state_directory(tmp_path / "isolated", "core")
    assert state_directory(isolated, "core") == isolated
    with pytest.raises(ValueError, match="不匹配"):
        state_directory(isolated, "ilink")


async def test_onebot_reuses_buffer_if_disconnected_during_submission():
    first, finished = asyncio.Event(), asyncio.Event()
    observed = []

    class Adapter:
        async def submit(self, message):
            observed.append(message.dedup_key)
            if len(observed) == 1:
                first.set()
                await asyncio.Future()
            receipt = asyncio.get_running_loop().create_future()
            receipt.set_result(True)
            finished.set()
            return receipt

    gateway = FakeGateway()
    app = web.Application()
    app.router.add_get("/", gateway.endpoint)
    stop = asyncio.Event()
    async with TestServer(app) as upstream:
        url = str(upstream.make_url("/").with_scheme("ws"))
        runner = asyncio.create_task(
            onebot.run(url, "synthetic-onebot", BOT, Adapter(), stop, reconnect_seconds=0.01)
        )
        try:
            await asyncio.wait_for(gateway.ready.wait(), 2)
            await gateway.send(FRIEND, "合成断线测试", 123)
            await asyncio.wait_for(first.wait(), 2)
            await gateway.socket.close()
            await asyncio.wait_for(finished.wait(), 2)
            assert len(observed) == 2 and len(set(observed)) == 1
        finally:
            stop.set()
            await asyncio.wait_for(runner, 3)


async def test_channel_health_is_scoped_and_keeps_last_success(tmp_path, monkeypatch):
    from bigfatfish.unified import service as runtime

    now = 25
    monkeypatch.setattr(runtime.time, "time", lambda: now)
    settings = Settings(_env_file=None, data_dir=tmp_path)
    async with Store.open(tmp_path / "db") as store:
        core = CoreService(settings, store, SyntheticModel())
        async with client(core, QQ) as qq, client(core, WX) as wx:
            path = "/v2/channel"
            assert (await qq.post(path + "/heartbeat", params={"online": True})).status_code == 204
            assert (await qq.get(path + "/health")).json() == {"online": True, "last": 25}
            assert (await wx.get(path + "/health")).json() == {"online": False, "last": None}
            now = 43
            assert (await qq.get(path + "/health")).json() == {"online": False, "last": 25}
            assert (await qq.post(path + "/heartbeat", params={"online": False})).status_code == 204
            assert (await qq.get(path + "/health")).json() == {"online": False, "last": 25}
        await core.close()
