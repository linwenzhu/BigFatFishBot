import asyncio
import base64
import hashlib
import json
import logging
import time

import httpx
import pytest
from aiohttp.test_utils import TestClient, TestServer
from cryptography.hazmat.primitives import padding
from cryptography.hazmat.primitives.ciphers import Cipher, algorithms, modes
from openilink import APIError, Client

from bigfatfish.channels import ilink, wecom
from bigfatfish.cli import JSONLog
from bigfatfish.dispatcher import Dispatcher
from bigfatfish.files import read_private, read_state


def test_current_qr_protocol_confirmation_pin_and_redirect(monkeypatch):
    phases = iter(["need_verifycode", "scaned_but_redirect", "confirmed"])

    def handle(request):
        assert request.headers["iLink-App-Id"] == "bot"
        if request.url.path.endswith("get_bot_qrcode"):
            assert request.method == "POST"
            assert json.loads(request.content) == {"local_token_list": []}
            return httpx.Response(200, json={"qrcode": "code", "qrcode_img_content": "image"})
        phase = next(phases)
        assert request.url.params["qrcode"] == "code"
        if phase == "scaned_but_redirect":
            assert request.url.params["verify_code"] == "012345"
        if phase == "confirmed":
            assert request.url.host == "regional.weixin.qq.com"
            assert "verify_code" not in request.url.params
        return httpx.Response(
            200,
            json={
                "status": phase,
                "redirect_host": "regional.weixin.qq.com",
                "ilink_bot_id": "bot-id",
                "bot_token": "mock-token",
            },
        )

    monkeypatch.setattr(ilink.time, "sleep", lambda _: None)
    rendered = []
    with httpx.Client(transport=httpx.MockTransport(handle)) as http:
        result = ilink.authorize(http, render=rendered.append, read_pin=lambda _: "012345")
    assert rendered == ["image"]
    assert result.bot_id == "bot-id"
    assert "mock-token" not in repr(result)


def test_ilink_never_sends_credentials_to_untrusted_domain():
    with pytest.raises(ValueError):
        ilink.trusted_origin("https://ilinkai.weixin.qq.com.example.test")
    with pytest.raises(ValueError):
        ilink.trusted_origin("https://ilinkai.weixin.qq.com@evil.example.test")


def test_ilink_send_business_error():
    with httpx.Client(
        transport=httpx.MockTransport(
            lambda _: httpx.Response(200, json={"ret": -14, "errmsg": "private"})
        )
    ) as http:
        api = Client(token="test", http_doer=ilink.Transport(http))
        with pytest.raises(APIError) as error:
            api.send_text("sender", "hello", "context")
        assert error.value.is_session_expired()
        assert "private" not in str(error.value)


@pytest.mark.parametrize("with_message_id", [False, True])
def test_ilink_send_response_diagnostics_are_redacted(caplog, with_message_id):
    result = {"ret": 0, "errmsg": "private-server-text"}
    if with_message_id:
        result["message_id"] = "private-server-id"
    caplog.set_level(logging.INFO, logger=ilink.__name__)
    with httpx.Client(
        transport=httpx.MockTransport(lambda _: httpx.Response(200, json=result))
    ) as http:
        api = Client(token="private-key", http_doer=ilink.Transport(http, alias="owner"))
        api.send_text("private-recipient", "private-reply", "private-context")
    line = JSONLog().format(
        next(record for record in caplog.records if record.name == ilink.__name__)
    )
    data = json.loads(line)
    assert data["event"] == "ilink_send_response"
    assert data["account_alias"] == "owner"
    assert data["http_status"] == 200 and data["platform_code"] == 0
    assert data["has_message_id"] is with_message_id
    assert "private-" not in line


async def test_ilink_poll_cursor_ack_and_exact_reply_context(tmp_path):
    stop = asyncio.Event()
    cursor_path = tmp_path / "cursor"
    replies = []
    updates = []

    def handle(request):
        payload = json.loads(request.content)
        if request.url.path.endswith("sendmessage"):
            replies.append(payload["msg"])
            return httpx.Response(200, json={"ret": 0})
        updates.append(payload["get_updates_buf"])
        if len(updates) > 1:
            return httpx.Response(200, json={"ret": 0, "get_updates_buf": "next"})
        assert request.headers["Authorization"] == "Bearer mock"
        return httpx.Response(
            200,
            json={
                "ret": 0,
                "get_updates_buf": "next",
                "msgs": [
                    {
                        "message_type": 1,
                        "message_id": 42,
                        "from_user_id": "friend",
                        "context_token": "context-a",
                        "item_list": [{"type": 1, "text_item": {"text": "hello"}}],
                    },
                    {
                        "message_type": 1,
                        "message_id": 43,
                        "from_user_id": "group-user",
                        "group_id": "group",
                        "context_token": "context-b",
                        "item_list": [{"type": 1, "text_item": {"text": "ignored"}}],
                    },
                ],
            },
        )

    async def bot(batch):
        assert len(batch) == 1
        assert batch[0].text == "hello"
        assert not cursor_path.exists()
        await batch[0].reply("answer", 0)
        stop.set()

    dispatcher = Dispatcher(bot, 5, 0)
    with httpx.Client(transport=httpx.MockTransport(handle)) as http:
        client = Client(token="mock", http_doer=ilink.Transport(http))
        async with asyncio.timeout(3):
            await ilink.poll("bot1", client, cursor_path, dispatcher, stop)
    assert read_private(cursor_path) == "next"
    assert [row["to_user_id"] for row in replies] == ["friend"]
    assert replies[0]["context_token"] == "context-a"


async def test_ilink_failed_handling_does_not_checkpoint(tmp_path):
    from openilink.types import GetUpdatesResp, MessageType, WeixinMessage

    stop = asyncio.Event()

    class FailingClient:
        def get_updates(self, cursor):
            return GetUpdatesResp(
                get_updates_buf="next",
                msgs=[
                    WeixinMessage(
                        message_id=1,
                        from_user_id="friend",
                        context_token="context",
                        message_type=MessageType.USER,
                    )
                ],
            )

    async def handle(batch):
        stop.set()
        raise RuntimeError("fake exception")

    dispatcher = Dispatcher(handle, 5, 0)
    with pytest.MonkeyPatch.context() as patch:
        patch.setattr(ilink, "extract_text", lambda _: "message")
        with pytest.raises(OSError):
            await ilink.poll("bot", FailingClient(), tmp_path / "checkpoint", dispatcher, stop)
    assert not (tmp_path / "checkpoint").exists()


KEY = b"a" * 32
CORP = "corp-test"
TOKEN = "callback-test"


def signed(plain: bytes, *, receiver=CORP, offset=0):
    packet = b"abcdefghijklmnop" + len(plain).to_bytes(4, "big") + plain + receiver.encode()
    padder = padding.PKCS7(256).padder()
    encryptor = Cipher(algorithms.AES(KEY), modes.CBC(KEY[:16])).encryptor()
    cipher = base64.b64encode(
        encryptor.update(padder.update(packet) + padder.finalize()) + encryptor.finalize()
    ).decode()
    stamp, nonce = str(int(time.time()) + offset), "test-nonce"
    signature = hashlib.sha1("".join(sorted([stamp, nonce, cipher, TOKEN])).encode()).hexdigest()
    return {"timestamp": stamp, "nonce": nonce, "msg_signature": signature}, cipher


def make_callback():
    return wecom.Callback(TOKEN, base64.b64encode(KEY).decode().rstrip("="), CORP)


async def test_wecom_encrypted_callback_and_shared_customer_entry(tmp_path):
    outbound = []
    stop = asyncio.Event()

    def handle(request):
        if request.url.path.endswith("gettoken"):
            return httpx.Response(200, json={"errcode": 0, "access_token": "mock-access"})
        assert request.url.params["access_token"] == "mock-access"
        data = json.loads(request.content)
        if request.url.path.endswith("sync_msg"):
            assert data["token"] == "mock-event-token"
            return httpx.Response(
                200,
                json={
                    "errcode": 0,
                    "next_cursor": "k-next",
                    "msg_list": [
                        {
                            "open_kfid": "kf",
                            "origin": 3,
                            "msgtype": "text",
                            "msgid": key,
                            "external_userid": user,
                            "text": {"content": "hello"},
                        }
                        for key, user in [("m1", "friend-a"), ("m2", "friend-b")]
                    ],
                },
            )
        outbound.append(data)
        return httpx.Response(200, json={"errcode": 0})

    users = set()

    async def bot(batch):
        message = batch[0]
        users.add(message.user)
        assert message.max_parts == 5
        await message.reply("answer", 0)

    dispatcher = Dispatcher(bot, 4, 0)
    async with httpx.AsyncClient(transport=httpx.MockTransport(handle)) as http:
        api = wecom.WeComAPI(http, CORP, "mock-secret")
        inbox = wecom.Inbox(tmp_path, "kf", api, dispatcher, stop)
        async with TestClient(
            TestServer(wecom.callback_app(make_callback(), {"kf": inbox}))
        ) as web:
            params, echo = signed(b"echo")
            result = await web.get("/wecom/callback", params=params | {"echostr": echo})
            assert result.status == 200
            assert await result.text() == "echo"
            for options in ({"receiver": "other"}, {"offset": -3600}):
                bad, echo = signed(b"echo", **options)
                result = await web.get("/wecom/callback", params=bad | {"echostr": echo})
                assert result.status == 403
            params, event = signed(
                b"<xml><Event>kf_msg_or_event</Event><OpenKfId>kf</OpenKfId>"
                b"<Token>mock-event-token</Token></xml>"
            )
            result = await web.post(
                "/wecom/callback",
                params=params | {"msg_signature": "0" * 40},
                data=f"<xml><Encrypt>{event}</Encrypt></xml>",
            )
            assert result.status == 403
            assert not inbox.path.exists()
            result = await web.post(
                "/wecom/callback", params=params, data=f"<xml><Encrypt>{event}</Encrypt></xml>"
            )
            assert result.status == 200
            assert read_state(inbox.path)["token"] == "mock-event-token"
            await inbox.sync("mock-event-token")
    assert len(users) == 2
    assert {item["touser"] for item in outbound} == {"friend-a", "friend-b"}
    assert len({item["msgid"] for item in outbound}) == 2
    assert read_state(inbox.path) == {"cursor": "k-next", "token": ""}


async def test_ilink_retries_http_errors_then_fences_expired_session(tmp_path, monkeypatch, caplog):
    caplog.set_level(logging.INFO, logger=ilink.__name__)
    results = iter(
        [
            httpx.Response(503, text="simulated transient failure"),
            httpx.Response(200, json={"ret": 0, "get_updates_buf": "after-retry"}),
            httpx.Response(200, json={"ret": -14}),
        ]
    )
    delays = []

    async def pause(stop, seconds):
        delays.append(seconds)

    async def handle(batch):
        pytest.fail("control responses never become chat messages")

    monkeypatch.setattr(ilink, "pause", pause)
    checkpoint = tmp_path / "cursor"
    with httpx.Client(transport=httpx.MockTransport(lambda _: next(results))) as http:
        sdk = Client(token="fixture", http_doer=ilink.Transport(http))
        dispatcher = Dispatcher(handle, 4, 0)
        await ilink.poll("bot", sdk, checkpoint, dispatcher, asyncio.Event())
    assert delays == [2, 0.25]
    assert read_private(checkpoint) == "after-retry"
    assert [record.msg for record in caplog.records] == [
        "ilink_poll_retry",
        "ilink_poll_recovered",
        "ilink_session_expired",
    ]
    assert caplog.records[1].attempt == 1


async def test_ilink_restart_uses_each_accounts_own_checkpoint(tmp_path, monkeypatch):
    saved = tmp_path / "cursors"
    saved.mkdir()
    ilink.atomic_write(saved / "owner", "resume-first")
    ilink.atomic_write(saved / "friend", "resume-second")
    requested = set()

    async def handle(batch):
        pytest.fail("expired sessions never emit chat messages")

    def transport(request):
        data = json.loads(request.content)
        token = request.headers["Authorization"]
        requested.add((token, data["get_updates_buf"]))
        return httpx.Response(200, json={"errcode": -14})

    real_client = httpx.Client

    def client(**kwargs):
        return real_client(transport=httpx.MockTransport(transport), **kwargs)

    root = tmp_path / "accounts"
    root.mkdir(mode=0o700)
    first = ilink.Credentials(token="test-first", bot_id="bot-first")
    second = ilink.Credentials(token="test-second", bot_id="bot-second")
    credentials = iter([first, second])
    monkeypatch.setattr(ilink, "authorize", lambda _: next(credentials))
    monkeypatch.setattr(ilink.httpx, "Client", client)
    ilink.login(root, "owner")
    ilink.login(root, "friend")
    dispatcher = Dispatcher(handle, 8, 0)
    stop = asyncio.Event()
    await asyncio.gather(
        ilink.run_account(root / "owner.json", saved, dispatcher, stop),
        ilink.run_account(root / "friend.json", saved, dispatcher, stop),
    )
    assert requested == {
        ("Bearer test-first", "resume-first"),
        ("Bearer test-second", "resume-second"),
    }
