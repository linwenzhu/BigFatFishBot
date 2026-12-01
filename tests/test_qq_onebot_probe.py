import json
from pathlib import Path
from runpy import run_path

import pytest
from aiohttp import web
from aiohttp.test_utils import TestServer
from pydantic import ValidationError

TOOL = run_path(str(Path(__file__).resolve().parents[1] / "scripts/qq_onebot_probe.py"))
Probe, ProbeConfig, ProbeError = (TOOL[name] for name in ("Probe", "ProbeConfig", "ProbeError"))
TOKEN = "synthetic-probe-token-long-enough"
BOT, FRIEND_A, FRIEND_B = 7210001, 7210002, 7210003
CHALLENGE = "synthetic"


def config(endpoint):
    return ProbeConfig(
        endpoint=endpoint,
        token=TOKEN,
        bot_id=BOT,
        friends={"friend-a": FRIEND_A, "friend-b": FRIEND_B},
    )


def event(peer, identifier, **changes):
    return {
        "post_type": "message",
        "message_type": "private",
        "sub_type": "friend",
        "self_id": BOT,
        "user_id": peer,
        "message_id": identifier,
        "message": [{"type": "text", "data": {"text": f"/ping {CHALLENGE}"}}],
        **changes,
    }


async def respond(socket, request, data, *, code=0, echo=None):
    await socket.send_json(
        {
            "echo": request["echo"] if echo is None else echo,
            "status": "ok" if code == 0 else "failed",
            "retcode": code,
            "data": data,
        }
    )


@pytest.mark.parametrize(
    "endpoint",
    [
        "ws://localhost:3001",
        "ws://127.0.0.2:3001",
        "ws://127.0.0.1:3001?access_token=bad",
        "ws://127.0.0.1:3001@external.invalid",
        "ws://127.0.0.1:3001\\@external.invalid",
        "ws://127.0.0.1:3001\n/",
    ],
)
def test_probe_rejects_non_literal_or_credential_bearing_endpoint(endpoint):
    with pytest.raises(ValidationError):
        config(endpoint)


async def test_two_friend_routing_echo_and_filters():
    requests = []
    callbacks = []
    action_result = {
        "get_login_info": {"user_id": BOT},
        "get_status": {"online": True},
        "get_friend_list": [{"user_id": FRIEND_A}, {"user_id": FRIEND_B}],
        "send_private_msg": {"message_id": 9898871},
    }

    async def gateway(request):
        assert request.headers["Authorization"] == f"Bearer {TOKEN}"
        socket = web.WebSocketResponse()
        await socket.prepare(request)
        async for message in socket:
            payload = message.json()
            requests.append(payload)
            action = payload["action"]
            if action == "get_friend_list":
                await respond(socket, payload, [], echo="unrelated")
                for rejected in (
                    event(FRIEND_A, 1, sub_type="group"),
                    event(FRIEND_A, 2, message_type="group"),
                    event(BOT, 3),
                    event(FRIEND_A, 4, self_id=123),
                    event(FRIEND_B, 5, post_type="message_sent"),
                    event(FRIEND_B, 6, message=[{"type": "image"}]),
                ):
                    await socket.send_json(rejected)
                await socket.send_json(event(FRIEND_A, 7211234))
                await socket.send_json(event(FRIEND_A, 7211234))
                await socket.send_json(event(FRIEND_B, 7211235))
            await respond(socket, payload, action_result[action])
        return socket

    app = web.Application()
    app.router.add_get("/", gateway)
    async with TestServer(app) as server:
        probe = Probe(
            config(str(server.make_url("/").with_scheme("ws"))),
            CHALLENGE,
            lambda name, fields: callbacks.append((name, fields)),
        )
        await probe.run(duration=0.25, api_timeout=0.1)
    sends = [request for request in requests if request["action"] == "send_private_msg"]
    assert [call["params"]["user_id"] for call in sends] == [FRIEND_A, FRIEND_B]
    assert probe.tested == {"friend-a": "ack", "friend-b": "ack"}
    assert all(
        call["params"]["message"] == [{"type": "text", "data": {"text": "pong synthetic"}}]
        for call in sends
    )
    raw = json.dumps(callbacks)
    assert raw.count('"api_ack"') == 2
    assert raw.count('"client_delivery": "unverified"') == 2
    assert all(
        str(value) not in raw for value in (TOKEN, BOT, FRIEND_A, FRIEND_B, 7211234, 9898871)
    )


async def test_reconnect_revalidates_and_never_retries_unknown_send():
    calls = []
    results = []
    connections = 0
    known = {
        "get_login_info": {"user_id": BOT},
        "get_status": {"online": True},
        "get_friend_list": [{"user_id": FRIEND_A}, {"user_id": FRIEND_B}],
    }

    async def gateway(request):
        nonlocal connections
        connections += 1
        number = connections
        socket = web.WebSocketResponse()
        await socket.prepare(request)
        async for message in socket:
            payload = message.json()
            action = payload["action"]
            calls.append((number, action, payload["params"]))
            if action in known:
                await respond(socket, payload, known[action])
                if action == "get_friend_list":
                    await socket.send_json(event(FRIEND_A, 454))
                    if number > 1:
                        await socket.send_json(event(FRIEND_B, 455))
            elif number == 1 and payload["params"]["user_id"] == FRIEND_A:
                await socket.close()
            else:
                await respond(socket, payload, {"errmsg": "private"}, code=100)
        return socket

    app = web.Application()
    app.router.add_get("/", gateway)
    async with TestServer(app) as server:
        probe = Probe(
            config(str(server.make_url("/").with_scheme("ws"))),
            CHALLENGE,
            lambda name, fields: results.append((name, fields)),
        )
        await probe.run(duration=0.4, api_timeout=0.1, reconnect_delay=0)
    assert connections == 2
    assert [action for _, action, _ in calls].count("get_login_info") == 2
    assert [params["user_id"] for _, action, params in calls if action == "send_private_msg"] == [
        FRIEND_A,
        FRIEND_B,
    ]
    assert probe.tested == {"friend-a": "unknown", "friend-b": "rejected"}
    assert "private" not in json.dumps(results)
    assert any(event == "api_outcome_unknown" for event, _ in results)


@pytest.mark.parametrize("redirect", [False, True])
async def test_probe_does_not_continue_on_bad_auth_or_redirect(redirect):
    disallowed_requests = []

    async def gateway(_request):
        if redirect:
            raise web.HTTPTemporaryRedirect("/unexpected")
        raise web.HTTPUnauthorized()

    async def unexpected(request):
        disallowed_requests.append(request)
        raise web.HTTPForbidden()

    app = web.Application()
    app.router.add_get("/", gateway)
    app.router.add_get("/unexpected", unexpected)
    async with TestServer(app) as server:
        probe = Probe(
            config(str(server.make_url("/").with_scheme("ws"))), CHALLENGE, lambda *_: None
        )
        with pytest.raises(ProbeError, match="HTTP (307|401)"):
            await probe.run(duration=0.5, api_timeout=0.2)
    assert not disallowed_requests and probe.connections == 0


async def test_one_active_message_and_no_replay_after_timeout():
    sends = []
    results = []
    known = {
        "get_login_info": {"user_id": BOT},
        "get_status": {"online": True},
        "get_friend_list": [{"user_id": FRIEND_A}, {"user_id": FRIEND_B}],
    }

    async def gateway(request):
        socket = web.WebSocketResponse()
        await socket.prepare(request)
        async for message in socket:
            payload = message.json()
            action = payload["action"]
            if action in known:
                await respond(socket, payload, known[action])
            elif action == "send_private_msg":
                sends.append(payload["params"])
                # Keep the connection alive, but never echo the proactive request.
                await socket.send_json(event(FRIEND_A, 789))
                await socket.send_json(event(FRIEND_B, 799))
                if len(sends) > 1:
                    await respond(socket, payload, {"message_id": 901})
        return socket

    app = web.Application()
    app.router.add_get("/", gateway)
    async with TestServer(app) as server:
        probe = Probe(
            config(str(server.make_url("/").with_scheme("ws"))),
            CHALLENGE,
            lambda name, fields: results.append((name, fields)),
        )
        await probe.run(duration=0.4, api_timeout=0.05, active_to="friend-b")
    assert [item["user_id"] for item in sends] == [FRIEND_B, FRIEND_A, FRIEND_B]
    assert sends[0]["message"][0]["data"]["text"] == "active-check synthetic"
    assert probe.active_result == "unknown"
    assert probe.tested == {"friend-a": "ack", "friend-b": "ack"}
    assert next(fields for name, fields in results if name == "api_outcome_unknown")["reason"] == (
        "TimeoutError"
    )
