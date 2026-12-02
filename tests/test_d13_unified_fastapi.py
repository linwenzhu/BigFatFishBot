import asyncio
import json
import os
import socket
import sys

import httpx
import pytest
from aiohttp import web
from aiohttp.test_utils import TestServer
from openilink import Client
from test_d12_taffy_skill import V2
from test_unified_core_v2 import (
    BOT,
    QQ,
    WX,
    FakeGateway,
    SyntheticModel,
    actor,
    envelope,
    provision,
)

from bigfatfish.channels import ilink, onebot
from bigfatfish.files import atomic_write, private_dir
from bigfatfish.messages import Message
from bigfatfish.persona.registry import PersonaRegistry
from bigfatfish.store import Store
from bigfatfish.unified.api import create_app
from bigfatfish.unified.channel import RemoteChannel
from bigfatfish.unified.directory import CoreDirectory
from bigfatfish.unified.handoff import handoff
from bigfatfish.unified.journal import Journal
from bigfatfish.unified.migration import rehearsal
from bigfatfish.unified.service import CoreService, Inbound, ReplyTask

BASE = "http://127.0.0.1:8810"
KEY = "adminD13" * 7
TOKENS = {"qq": QQ, "ilink": WX}


async def setup_core(settings, qq, wx, model, limits=(0, 0, 0)):
    left = CoreService(settings, qq, model, receipt_seconds=1)
    right = CoreService(
        settings.model_copy(update={"admin_ids": frozenset()}),
        wx,
        model,
        receipt_seconds=1,
        engines=left.bot.engines,
    )
    directory = CoreDirectory({"qq": left, "ilink": right}, release="c2006a3")
    await directory.activate(limits)
    return directory


def client(app, channel=None):
    return httpx.AsyncClient(
        transport=httpx.ASGITransport(app=app),
        base_url=BASE,
        headers={"Authorization": f"Bearer {TOKENS[channel]}"} if channel else {},
    )


async def allow(store, user):
    await store.register(user)
    await store.set_state(user, "allowed")
    await store.consent(user)


async def admin_login(http):
    session = await http.post("/v2/admin/login", headers={"Origin": BASE}, json={"credential": KEY})
    assert session.status_code == 200
    return {"Origin": BASE, "X-CSRF-Token": session.json()["csrf"]}


async def admin_do(http, headers, body):
    nonce = await http.post("/v2/admin/confirmation", headers=headers, json=body)
    assert nonce.status_code == 200
    return await http.post("/v2/admin/operations", headers=headers, json=body | nonce.json())


async def test_dual_api_concurrent_users_scoped_memory_profiles_and_global_cost(tmp_path):
    settings = provision(tmp_path)
    (settings.persona_dir / "ace_taffy.json").write_bytes(V2.read_bytes())
    active_delivery = tmp_path / "reply-delivery.json"
    active_delivery.write_bytes((V2.parents[2] / "reply-delivery.json").read_bytes())
    active_delivery.chmod(0o600)
    model = SyntheticModel()
    async with Store.open(tmp_path / "qq.sqlite3") as qq, Store.open(tmp_path / "wx.sqlite3") as wx:
        directory = await setup_core(settings, qq, wx, model, (4, 0, 0))
        app = create_app(directory, TOKENS, admin_key=KEY)
        a = actor("qq", BOT, 60001)
        b = actor("ilink", BOT, 60001)
        c = actor("ilink", BOT, 60002)
        await allow(qq, a)
        await allow(wx, b)
        await allow(wx, c)
        assert a != b
        for store, user, role in (
            (qq, a, "ace_taffy"),
            (wx, b, "shen_jianwei"),
            (wx, c, "ace_taffy"),
        ):
            await store.grant_persona(user, role, True)
            await store.select_persona(user, role)
        await directory.route("qq").bot.memories.remember(
            a,
            "ace_taffy",
            2,
            "喜爱的颜色=合成海绿标记",
            pinned=True,
        )
        sent = []
        async with client(app, "qq") as q, client(app, "ilink") as w, client(app) as admin:
            channels = {
                "qq": RemoteChannel(q, "qq", poll_seconds=0.001),
                "ilink": RemoteChannel(w, "ilink", poll_seconds=0.001),
            }

            async def submit(channel, sender, text, key):
                async def deliver(content, index):
                    sent.append((channel, sender, index, content))

                event = Message(
                    channel=channel,
                    account=str(BOT),
                    sender=str(sender),
                    message_id=key,
                    text=text,
                    reply=deliver,
                )
                done = await channels[channel].submit(event)
                return await asyncio.wait_for(done, 5)

            assert all(
                await asyncio.gather(
                    submit("qq", 60001, "合成问题甲", "1"),
                    submit("ilink", 60001, "合成问题乙", "1"),
                    submit("ilink", 60002, "合成问题丙", "1"),
                )
            )
            queues = {
                row[-1]["content"]: json.dumps(row, ensure_ascii=False) for row in model.calls
            }
            assert any(
                "合成海绿标记" in value and "合成问题甲" in value for value in queues.values()
            )
            assert all(
                "合成海绿标记" not in value
                for value in queues.values()
                if "合成问题甲" not in value
            )
            assert sum("自称输出协议" in packet for packet in queues.values()) == 2
            assert all("山岭折纸秘密" not in packet for packet in queues.values())
            assert all("一到三个自然短句" in packet for packet in queues.values())
            assert len(model.calls) == 3
            assert (await q.get("/v2/channel/pending", params={"account": str(BOT)})).json() == []
            foreign_id = (await qq._rows("SELECT id FROM inbound_tasks"))[0][0]
            assert (await w.get(f"/v2/tasks/{foreign_id}")).status_code == 404
            assert not await qq._rows("SELECT 1 FROM users WHERE id=?", (b,))
            assert not await wx._rows("SELECT 1 FROM users WHERE id=?", (a,))

            assert (await admin.get("/v2/admin/users")).status_code == 401
            headers = await admin_login(admin)
            users = (await admin.get("/v2/admin/users?channel=ilink")).json()
            assert len(users) == 2 and all(u["channel"] == "ilink" for u in users)
            assert not any(u["id"] in {b, c} for u in users)
            usage = (await admin.get("/v2/admin/usage")).json()
            assert usage["requests"] == 3 and usage["billed_micros"] is None
            assert {(row["channel"], row["persona"]) for row in usage["personas"]} == {
                ("qq", "ace_taffy"),
                ("ilink", "shen_jianwei"),
                ("ilink", "ace_taffy"),
            }
            body = {"action": "disable", "persona": "ace_taffy"}
            assert (await admin_do(admin, headers, body)).status_code == 200
            assert (await directory.route("qq").bot.personas.resolve(a))[0].id == "default"
            assert (await directory.route("ilink").bot.personas.resolve(c))[0].id == "default"
            assert "ace_taffy" in await wx.persona_grants(c)
            assert [
                item["channel"] for item in (await admin.get("/v2/admin/tasks?channel=qq")).json()
            ] == ["qq"]

            await asyncio.gather(
                submit("qq", 60001, "额度甲", "2"), submit("ilink", 60001, "额度乙", "2")
            )
            assert len(model.calls) == 4
            assert (await admin.get("/v2/admin/overview")).json()["model"]["requests"] == 4
        await directory.close()


async def test_adapter_heartbeats_and_confirmed_recovery_scope(tmp_path):
    settings = provision(tmp_path)
    async with Store.open(":memory:") as qq, Store.open(":memory:") as wx:
        directory = await setup_core(settings, qq, wx, SyntheticModel())
        app = create_app(directory, TOKENS, admin_key=KEY)
        async with client(app, "qq") as q, client(app, "ilink") as w, client(app) as admin:
            base = "/v2/channel/heartbeat"

            def heartbeat(char, count):
                return {
                    "instance": char * 32,
                    "version": "c2006a3",
                    "accounts": count,
                    "bindings": count,
                }

            await q.post(base, params={"online": True}, json=heartbeat("a", 1))
            await w.post(base, params={"online": True}, json=heartbeat("b", 3))
            headers = await admin_login(admin)
            restart = {"action": "restart_adapter", "channel": "ilink"}
            assert (await admin_do(admin, headers, restart)).status_code == 200
            assert (
                "X-BFF-Adapter-Restart"
                not in (await q.post(base, params={"online": True}, json=heartbeat("a", 1))).headers
            )
            assert (await w.post(base, params={"online": True}, json=heartbeat("b", 3))).headers[
                "X-BFF-Adapter-Restart"
            ] == "1"
            assert (
                "X-BFF-Adapter-Restart"
                not in (await w.post(base, params={"online": True}, json=heartbeat("c", 3))).headers
            )
            assert (
                await w.get("/v2/channel/pending", params={"account": str(BOT)})
            ).status_code == 404
            overview = (await admin.get("/v2/admin/overview")).json()
            assert (
                overview["channels"]["ilink"]["accounts"] == 3
                and overview["channels"]["qq"]["accounts"] == 1
            )
            assert (await admin.get("/v2/admin/events")).json()[0]["channel"] == "ilink"
        await directory.close()


@pytest.mark.parametrize("mode, outcome", [("api", "rejected"), ("timeout", "unknown")])
async def test_ilink_reply_receipt_distinguishes_protocol_rejection_and_timeout(mode, outcome):
    def transport(request):
        if request.url.path.endswith("getupdates"):
            return httpx.Response(
                200,
                json={
                    "ret": 0,
                    "msgs": [
                        {
                            "message_type": 1,
                            "message_id": 10,
                            "from_user_id": "synthetic",
                            "context_token": "mock",
                            "item_list": [{"type": 1, "text_item": {"text": "测试"}}],
                        }
                    ],
                },
            )
        if mode == "api":
            return httpx.Response(200, json={"ret": -14})
        raise httpx.ReadTimeout("mock transport", request=request)

    with httpx.Client(transport=httpx.MockTransport(transport)) as http:
        sdk = Client(token="simulated", http_doer=ilink.Transport(http))
        (raw,) = sdk.get_updates("").msgs
        message = ilink.inbound("mock-account", sdk, raw)
        assert (
            await RemoteChannel._send(message, ReplyTask(id="stub", index=0, text="合成回复"))
            == outcome
        )


async def test_qq_adapter_reconstruction_sends_only_definitely_unclaimed_parts(tmp_path):
    settings = provision(tmp_path)
    async with Store.open(":memory:") as qq, Store.open(":memory:") as wx:
        directory = await setup_core(settings, qq, wx, SyntheticModel())
        core = directory.route("qq")
        app = create_app(directory, TOKENS)
        user = actor("qq", BOT, 36001)
        await allow(qq, user)

        async def seed(key, ambiguous):
            original = Inbound(**envelope("合成", key=key, sender=36001))
            from bigfatfish.store import fingerprint

            dedup = fingerprint("qq", original.account, original.sender, original.message_id)
            task = (
                await core.journal.insert(
                    "qq",
                    user,
                    dedup,
                    fingerprint(original.model_dump_json()),
                    original.text,
                    route=(
                        original.account,
                        original.sender,
                        original.message_id,
                        original.chunk_bytes,
                        original.max_parts,
                    ),
                )
            )[0]
            await core.journal.begin([task], "default")
            rows = await core.journal.stage(task, ["第一片", "余下片"])
            assert await core.journal.transition(rows[0][0], "ready", "sending")
            if not ambiguous:
                assert await core.journal.transition(rows[0][0], "sending", "accepted")
            return task

        good = await seed("good", False)
        bad = await seed("bad", True)
        sent = []
        async with client(app, "qq") as q:
            bridge = RemoteChannel(q, "qq", poll_seconds=0.001)
            bridge.connection(True)

            async def send(recipient, text):
                sent.append((recipient, text))

            restoring = asyncio.create_task(bridge.restore_qq(BOT, send))
            try:
                async with asyncio.timeout(7):
                    while (await core.journal.by_id("qq", good))[6] != "completed" or (
                        await core.journal.by_id("qq", bad)
                    )[6] != "unknown":
                        await asyncio.sleep(0.01)
            finally:
                restoring.cancel()
                await asyncio.gather(restoring, return_exceptions=True)
                await bridge.close()
        assert sent == [(36001, "余下片")]
        assert (await core.journal.parts(bad))[0][3] == "unknown"
        assert await qq._rows("SELECT task_id FROM d13_qq_routes") == []
        await directory.close()


def test_split_rehearsal_preserves_both_v11_scopes_and_exact_binding_bytes(tmp_path):
    async def seed(path, user):
        async with Store.open(path) as store:
            await allow(store, user)
            await store.save_turn(user, "样本提问", "样本回复")

    qq = private_dir(tmp_path / "qq-source") / "bot.sqlite3"
    wx = private_dir(tmp_path / "wx-source") / "bot.sqlite3"
    asyncio.run(seed(qq, "q"))
    asyncio.run(seed(wx, "w"))
    state = private_dir(tmp_path / "wx-state")
    original = private_dir(state / "ilink") / "first.json"
    atomic_write(original, '{"synthetic":true}')
    cursor = private_dir(state / "ilink-cursors") / "first"
    cursor.write_bytes(b"opaque\r\n")
    cursor.chmod(0o600)
    result = rehearsal(qq, wx, tmp_path / "candidate", state)
    assert result["rollback_v11"] == "ok" and result["integrity"] == "ok"
    assert result["binding_backup"] == {"ilink": 1, "ilink-cursors": 1}
    assert (tmp_path / "candidate/adapter/ilink-cursors/first").read_bytes() == cursor.read_bytes()
    assert all(row["rows"]["turns"] == 1 for row in result["channels"].values())


def test_verified_role_rollback_survives_core_restart(tmp_path):
    ident = "isolated-role"
    active = tmp_path / f"{ident}.json"
    newer = json.dumps(
        {"id": ident, "name": "合成角色", "version": 2, "core": "新版本"}, ensure_ascii=False
    )
    older = json.dumps(
        {"id": ident, "name": "合成角色", "version": 1, "core": "旧版本"}, ensure_ascii=False
    )
    atomic_write(active, newer)
    archive = tmp_path / "versions"
    first = private_dir(archive / "v1")
    atomic_write(first / f"{ident}.json", older)
    registry = PersonaRegistry(tmp_path, "默认")
    registry.reload(rollback=(ident, 1))
    assert registry.get(ident).version == 1
    assert PersonaRegistry(tmp_path, "默认").get(ident).version == 1
    assert (archive / "v2" / active.name).read_text() == newer


def test_offline_handoff_adds_marker_and_quarantines_unconfirmed_sends(tmp_path):
    qq, wx = (private_dir(tmp_path / name) for name in ("qq", "wx"))
    atomic_write(private_dir(wx / "ilink") / "fixture.json", '{"fixture":true}')
    atomic_write(private_dir(wx / "ilink-cursors") / "fixture", "cursor-42")

    async def create():
        for folder in (qq, wx):
            async with Store.open(folder / "bot.sqlite3"):
                pass

    asyncio.run(create())
    assert handoff(qq, wx, tmp_path / "before", "adopt")["binding_backup"]["ilink"] == 1
    assert (wx / ".bigfatfish-v2").read_text() == "core"

    async def leave_claimed():
        async with Store.open(wx / "bot.sqlite3") as store:
            await allow(store, "user")
            journal = Journal(store)
            item = await journal.insert("ilink", "user", "stable-input", "digest", "合成")
            await journal.begin([item[0]], "default")
            parts = await journal.stage(item[0], ["先发送", "未发送"])
            assert await journal.transition(parts[0][0], "ready", "sending")

    asyncio.run(leave_claimed())
    assert handoff(qq, wx, tmp_path / "rollback", "rollback")["quarantined"] == 1

    async def verify():
        async with Store.open(wx / "bot.sqlite3") as store:
            assert await store.claim(["stable-input"]) == [False]
            assert await store._rows("SELECT outcome FROM outbound_parts ORDER BY position") == [
                ("unknown",),
                ("cancelled",),
            ]

    asyncio.run(verify())
    assert (wx / "ilink-cursors" / "fixture").read_text() == "cursor-42"


async def test_roundtrip_with_real_core_and_separate_gateway_shutdowns(tmp_path, monkeypatch):
    """Use real loopback sockets for the Core and OneBot and SDK MockTransport for iLink."""
    with socket.socket() as reservation:
        reservation.bind(("127.0.0.1", 0))
        port = reservation.getsockname()[1]
    from bigfatfish.unified.cli import state_directory

    for channel, sender in (("qq", 60005), ("ilink", 60006)):
        root = state_directory(tmp_path / channel, "core")
        async with Store.open(root / "bot.sqlite3") as store:
            await allow(store, actor(channel, BOT, sender))
    config = tmp_path / "dual.json"
    atomic_write(
        config,
        json.dumps(
            {
                "qq": str(tmp_path / "qq"),
                "ilink": str(tmp_path / "ilink"),
                "limits": [100, 1000000, 0],
            }
        ),
    )
    endpoint = f"http://127.0.0.1:{port}"
    command = [
        sys.executable,
        "-m",
        "bigfatfish.unified.cli",
        "core",
        "--demo",
        "--dual-config",
        str(config),
        "--port",
        str(port),
    ]
    options = {"env": os.environ | {"BFF_V2_QQ_TOKEN": QQ, "BFF_V2_ILINK_TOKEN": WX}}
    gateway = FakeGateway()
    socket_app = web.Application()
    socket_app.router.add_get("/", gateway.endpoint)
    async with (
        TestServer(socket_app) as server,
        httpx.AsyncClient(
            base_url=endpoint, headers={"Authorization": "Bearer " + QQ}, trust_env=False
        ) as q,
        httpx.AsyncClient(
            base_url=endpoint, headers={"Authorization": "Bearer " + WX}, trust_env=False
        ) as w,
    ):

        async def launch():
            child = await asyncio.create_subprocess_exec(
                *command,
                stdout=asyncio.subprocess.DEVNULL,
                stderr=asyncio.subprocess.DEVNULL,
                **options,
            )
            try:
                async with asyncio.timeout(15):
                    while child.returncode is None:
                        try:
                            if (await q.get("/health")).is_success:
                                return child
                        except httpx.TransportError:
                            pass
                        await asyncio.sleep(0.06)
            except TimeoutError:
                child.kill()
                await child.wait()
                raise
            raise AssertionError("isolation Core exited unexpectedly")

        async def stop_process(child):
            if child.returncode is None:
                child.terminate()
            await asyncio.wait_for(child.wait(), 12)

        async def qq_adapter():
            stop = asyncio.Event()
            remote = RemoteChannel(q, "qq", poll_seconds=0.015)
            gateway.ready.clear()
            runner = asyncio.create_task(
                onebot.run(
                    str(server.make_url("/").with_scheme("ws")),
                    "synthetic-onebot",
                    BOT,
                    remote,
                    stop,
                    reconnect_seconds=0.02,
                )
            )
            await asyncio.wait_for(gateway.ready.wait(), 5)
            return stop, runner, remote

        inputs = []
        delivered = asyncio.Queue()
        bindings = private_dir(tmp_path / "mock-bindings")
        cursors = private_dir(tmp_path / "mock-cursors")
        checkpoint = cursors / "fixture"
        atomic_write(
            bindings / "fixture.json", json.dumps({"token": "synthetic", "bot_id": str(BOT)})
        )
        loop = asyncio.get_running_loop()

        def simulator(request):
            body = json.loads(request.content)
            if request.url.path.endswith("sendmessage"):
                msg = body["msg"]
                loop.call_soon_threadsafe(
                    delivered.put_nowait, msg["item_list"][0]["text_item"]["text"]
                )
                return httpx.Response(200, json={"ret": 0})
            cursor = int(body["get_updates_buf"] or 0)
            if cursor == len(inputs):
                return httpx.Response(
                    200, json={"ret": 0, "get_updates_buf": str(cursor), "msgs": []}
                )
            eid, text = inputs[cursor]
            return httpx.Response(
                200,
                json={
                    "ret": 0,
                    "get_updates_buf": str(cursor + 1),
                    "msgs": [
                        {
                            "message_type": 1,
                            "message_id": eid,
                            "from_user_id": "60006",
                            "context_token": "private-context",
                            "item_list": [{"type": 1, "text_item": {"text": text}}],
                        }
                    ],
                },
            )

        def wx_adapter(sdk):
            stop = asyncio.Event()
            remote = RemoteChannel(w, "ilink", poll_seconds=0.015)

            async def local_run(path, cursors, adapter, stop, *, credential):
                await ilink.poll(credential.bot_id, sdk, cursors / path.stem, adapter, stop)

            monkeypatch.setattr(ilink, "run_account", local_run)
            worker = asyncio.create_task(
                ilink.supervise_accounts(bindings, cursors, remote, stop, interval=0.03)
            )
            return stop, worker, remote

        async def stop_adapter(job):
            stop, worker, remote = job
            stop.set()
            await asyncio.wait_for(worker, 10)
            await remote.close()

        async def say_qq(text, eid):
            await gateway.send(60005, text, eid)
            assert (await gateway.reply()) == (60005, "本地演练回复：" + text)

        async def say_wx(text, eid):
            inputs.append((eid, text))
            assert await asyncio.wait_for(delivered.get(), 6) == "本地演练回复：" + text

        process = await launch()
        qrunner = wrunner = None
        with httpx.Client(transport=httpx.MockTransport(simulator)) as sdk_http:
            sdk = Client(token="synthetic", http_doer=ilink.Transport(sdk_http))
            try:
                qrunner, wrunner = await qq_adapter(), wx_adapter(sdk)
                await asyncio.gather(say_qq("Q1", 1), say_wx("W1", 1))
                await stop_adapter(wrunner)
                wrunner = None
                await say_qq("Q2", 2)
                wrunner = wx_adapter(sdk)
                await stop_adapter(qrunner)
                qrunner = None
                await say_wx("W2", 2)
                qrunner = await qq_adapter()
                await stop_process(process)
                await gateway.send(60005, "Q3", 3)
                process = await launch()
                assert await gateway.reply() == (60005, "本地演练回复：Q3")
                await say_wx("W3", 3)
                # Both protocols replay old identifiers with their original payload.
                inputs.append((3, "W3"))
                await gateway.send(60005, "Q3", 3)
                await asyncio.gather(say_qq("Q4", 4), say_wx("W4", 4))
                assert delivered.empty() and gateway.replies.empty()
            finally:
                for runner in (qrunner, wrunner):
                    if runner:
                        await stop_adapter(runner)
                await stop_process(process)
    assert checkpoint.read_text() == "5"
