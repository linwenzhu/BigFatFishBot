import asyncio
import json
import time

import httpx
import pytest

from bigfatfish.channels import ilink
from bigfatfish.channels.ilink_realname import AuthorizationError
from bigfatfish.files import atomic_write

TICKET = "12003456" * 4


def report_ticket(value=TICKET):
    return {
        "data": {
            "bot_spam_ticket": value,
            "auth_url": "liteapp://wxalite/synthetic",
            "expire_time": str(int(time.time() + 120)),
        }
    }


def test_other_owner_flow_sends_ticket_only_after_approval(monkeypatch):
    requests = []
    renders = []
    phases = iter(["need_verifycode", "scaned_but_redirect", "confirmed"])

    def route(request):
        stage = request.url.path.rsplit("/", 1)[-1]
        requests.append(stage)
        if stage == "botrealnameverifycgi":
            assert request.url.host == "weixin110.qq.com"
            assert not request.headers.get("Authorization")
            if request.url.params["step"] == "get_auth_url":
                assert request.url.params["plugin_version"] == ilink.VERSION
                return httpx.Response(200, json=report_ticket())
            assert request.url.params["bot_spam_ticket"] == TICKET
            return httpx.Response(200, json={"data": {"auth_status": "1"}})
        if stage == "get_bot_qrcode":
            body = json.loads(request.content)
            assert body["bot_spam_ticket"] == TICKET and body["local_token_list"] == []
            assert "bot_spam_business_data" in body
            return httpx.Response(
                200, json={"qrcode": "binding", "qrcode_img_content": "second-qr"}
            )
        assert request.url.params["qrcode"] == "binding"
        status = next(phases)
        if status == "scaned_but_redirect":
            assert request.url.params["verify_code"] == "012345"
        else:
            assert "verify_code" not in request.url.params
        if status == "confirmed":
            assert request.url.host == "regional.weixin.qq.com"
        return httpx.Response(
            200,
            json={
                "status": status,
                "redirect_host": "regional.weixin.qq.com",
                "bot_token": "test-token",
                "ilink_user_id": "friend-id",
                "ilink_bot_id": "bot-id",
            },
        )

    monkeypatch.setattr(ilink.time, "sleep", lambda _: None)
    with httpx.Client(transport=httpx.MockTransport(route)) as http:
        credentials = ilink.authorize(
            http,
            render=renders.append,
            read_pin=lambda _: "012345",
            other_owner=True,
            require_pin=True,
        )
    assert requests[:3] == ["botrealnameverifycgi", "botrealnameverifycgi", "get_bot_qrcode"]
    assert renders == ["liteapp://wxalite/synthetic", "second-qr"]
    assert credentials.user_id == "friend-id"
    assert TICKET not in repr(credentials)


@pytest.mark.parametrize(("statuses", "expected_count"), [([2], 1), ([3, 3], 2)])
def test_rejected_or_invalid_ticket_cannot_request_binding(statuses, expected_count):
    status = iter(statuses)
    gets = 0

    def route(request):
        nonlocal gets
        assert request.url.host == "weixin110.qq.com"
        if request.url.params["step"] == "get_auth_url":
            gets += 1
            return httpx.Response(200, json=report_ticket())
        return httpx.Response(200, json={"auth_status": next(status)})

    with (
        httpx.Client(transport=httpx.MockTransport(route)) as http,
        pytest.raises(AuthorizationError),
    ):
        ilink.authorize(http, render=lambda _: None, other_owner=True)
    assert gets == expected_count


def test_adding_same_scanner_under_another_alias_is_rejected(tmp_path, monkeypatch):
    values = iter(
        [
            ilink.Credentials(token="owner-token", bot_id="owner-old", user_id="same-scanner"),
            ilink.Credentials(token="friend-token", bot_id="owner-new", user_id="same-scanner"),
        ]
    )
    monkeypatch.setattr(ilink, "authorize", lambda _: next(values))
    ilink.login(tmp_path, "owner")
    with pytest.raises(AuthorizationError, match="已绑定"):
        ilink.login(tmp_path, "friend")
    assert not (tmp_path / "friend.json").exists()


async def test_add_replace_and_expiry_do_not_restart_healthy_peer(tmp_path, monkeypatch):
    directory = tmp_path / "ilink"
    directory.mkdir()
    started = asyncio.Queue()
    stop = asyncio.Event()

    async def run(path, cursors, dispatcher, account_stop, *, credential):
        await started.put((path.stem, credential.bot_id, account_stop))
        if credential.bot_id == "friend-expired":
            return
        await account_stop.wait()

    monkeypatch.setattr(ilink, "run_account", run)

    def save(alias, bot):
        atomic_write(directory / f"{alias}.json", json.dumps({"bot_id": bot, "token": "fixture"}))

    save("owner", "owner")
    worker = asyncio.create_task(
        ilink.supervise_accounts(
            directory,
            tmp_path,
            None,
            stop,
            interval=0.005,
        )
    )
    try:
        async with asyncio.timeout(2):
            name, _, owner_stop = await started.get()
            assert name == "owner"
            save("friend", "friend-expired")
            assert (await started.get())[:2] == ("friend", "friend-expired")
            await asyncio.sleep(0.02)
            assert started.empty()
            assert not owner_stop.is_set()
            save("friend", "friend-replacement")
            assert (await started.get())[:2] == ("friend", "friend-replacement")
            assert not owner_stop.is_set()
    finally:
        stop.set()
        await worker


async def test_failed_ilink_account_restarts_without_credential_change(tmp_path, monkeypatch):
    atomic_write(tmp_path / "owner.json", '{"bot_id":"owner","token":"fixture"}')
    atomic_write(tmp_path / "friend.json", '{"bot_id":"friend","token":"fixture"}')
    started = asyncio.Queue()
    stop = asyncio.Event()
    attempts = {}

    async def run(path, cursors, adapter, account_stop, *, credential):
        alias = path.stem
        attempts[alias] = attempts.get(alias, 0) + 1
        await started.put((alias, attempts[alias]))
        if alias == "owner" and attempts[alias] == 1:
            raise OSError("message processing failed before cursor checkpoint")
        await account_stop.wait()

    monkeypatch.setattr(ilink, "run_account", run)
    task = asyncio.create_task(
        ilink.supervise_accounts(tmp_path, tmp_path, None, stop, interval=0.01)
    )
    try:
        async with asyncio.timeout(3):
            observed = {await started.get(), await started.get(), await started.get()}
        assert observed == {("owner", 1), ("owner", 2), ("friend", 1)}
    finally:
        stop.set()
        await task
    assert attempts == {"owner": 2, "friend": 1}
