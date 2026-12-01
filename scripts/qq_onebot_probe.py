"""Isolated OneBot 11 forward WebSocket probe for two consenting QQ friends."""

import argparse
import asyncio
import hashlib
import hmac
import json
import os
import re
import secrets
from collections import deque
from collections.abc import Callable
from datetime import UTC, datetime
from pathlib import Path
from urllib.parse import urlsplit

import aiohttp
from pydantic import BaseModel, ConfigDict, PositiveInt, SecretStr, model_validator

from bigfatfish.files import read_private

LABELS = ("friend-a", "friend-b")
EVENT_LIMIT = 32
Reporter = Callable[[str, dict], None]


class ProbeConfig(BaseModel):
    model_config = ConfigDict(extra="forbid", strict=True)
    endpoint: str
    token: SecretStr
    bot_id: PositiveInt
    friends: dict[str, PositiveInt]

    @model_validator(mode="after")
    def local_authenticated_endpoint(self):
        url = urlsplit(self.endpoint)
        if (
            url.scheme != "ws"
            or not url.port
            or url.netloc not in {f"127.0.0.1:{url.port}", f"[::1]:{url.port}"}
            or any(character.isspace() for character in self.endpoint)
            or "\\" in self.endpoint
            or url.query
            or url.fragment
            or not re.fullmatch(r"[A-Za-z0-9_-]{32,128}", self.token.get_secret_value())
        ):
            raise ValueError("使用本机 WebSocket 地址和独立随机 Token")
        if set(self.friends) != set(LABELS) or len(set(self.friends.values()) | {self.bot_id}) != 3:
            raise ValueError("机器人及两位预先同意的好友必须是三个不同 QQ 账号")
        return self


class Disconnected(Exception):
    pass


class ProbeError(Exception):
    pass


class ApiRejected(ProbeError):
    def __init__(self, retcode: int | None):
        self.retcode = retcode


class OneBotSession:
    def __init__(self, socket, timeout: float, reporter: Reporter):
        self.socket = socket
        self.timeout = timeout
        self.report = reporter
        self.events: deque[dict] = deque(maxlen=EVENT_LIMIT)

    async def receive(self) -> dict:
        while True:
            message = await self.socket.receive()
            if message.type == aiohttp.WSMsgType.TEXT:
                try:
                    value = json.loads(message.data)
                except ValueError:
                    self.report("malformed_event", {})
                    continue
                if isinstance(value, dict):
                    return value
            elif message.type not in {
                aiohttp.WSMsgType.BINARY,
                aiohttp.WSMsgType.PING,
                aiohttp.WSMsgType.PONG,
            }:
                raise Disconnected

    async def call(self, action: str, params: dict) -> object:
        echo = secrets.token_hex(16)
        async with asyncio.timeout(self.timeout):
            await self.socket.send_json({"action": action, "params": params, "echo": echo})
            while True:
                packet = await self.receive()
                if packet.get("echo") == echo:
                    code = packet.get("retcode")
                    if packet.get("status") != "ok" or type(code) is not int or code != 0:
                        raise ApiRejected(code if type(code) is int else None)
                    return packet.get("data")
                if packet.get("post_type") == "message":
                    if len(self.events) == EVENT_LIMIT:
                        self.report("event_queue_full", {})
                        continue
                    self.events.append(packet)

    async def next_event(self) -> dict:
        if self.events:
            return self.events.popleft()
        return await self.receive()


class Probe:
    def __init__(self, config: ProbeConfig, challenge: str, reporter: Reporter):
        self.config = config
        self.challenge = challenge
        self.report = reporter
        self.tested: dict[str, str] = {}
        self.active_attempted = False
        self.active_result: str | None = None
        self.connections = 0

    def tag(self, kind: str, value: int | str) -> str:
        key = self.config.token.get_secret_value().encode()
        scope = f"{kind}:{self.config.bot_id}:{value}".encode()
        return hmac.new(key, scope, hashlib.sha256).hexdigest()[:16]

    async def verify(self, session: OneBotSession):
        bot = await session.call("get_login_info", {})
        if (
            not isinstance(bot, dict)
            or type(bot.get("user_id")) is not int
            or bot["user_id"] != self.config.bot_id
        ):
            raise ProbeError("gateway returned a different QQ identity")
        status = await session.call("get_status", {})
        if not isinstance(status, dict) or status.get("online") is not True:
            raise ProbeError("QQ account is offline")
        friends = await session.call("get_friend_list", {})
        if not isinstance(friends, list):
            raise ProbeError("invalid friend list response")
        expected = set(self.config.friends.values())
        if not expected.issubset(
            {
                row.get("user_id")
                for row in friends
                if isinstance(row, dict) and type(row.get("user_id")) is int
            }
        ):
            raise ProbeError("both consenting friends must be accepted in QQ")
        self.connections += 1
        self.report(
            "handshake_ok",
            {
                "connection": self.connections,
                "bot_scope": self.tag("bot", self.config.bot_id),
                "verified_friends": list(LABELS),
            },
        )

    def match(self, packet: dict) -> tuple[str, int] | None:
        if (
            packet.get("post_type") != "message"
            or packet.get("message_type") != "private"
            or packet.get("sub_type") != "friend"
            or type(packet.get("self_id")) is not int
            or packet["self_id"] != self.config.bot_id
            or type(packet.get("user_id")) is not int
            or type(packet.get("message_id")) is not int
        ):
            return None
        label = next(
            (label for label, friend in self.config.friends.items() if friend == packet["user_id"]),
            None,
        )
        segments = packet.get("message")
        if not label or not isinstance(segments, list) or not 1 <= len(segments) <= 8:
            return None
        pieces = []
        for segment in segments:
            if not isinstance(segment, dict) or segment.get("type") != "text":
                return None
            data = segment.get("data")
            if (
                not isinstance(data, dict)
                or not isinstance(data.get("text"), str)
                or len(data["text"]) > 80
            ):
                return None
            pieces.append(data["text"])
        if "".join(pieces).strip() != f"/ping {self.challenge}":
            return None
        return label, packet["message_id"]

    async def send_once(
        self, session: OneBotSession, label: str, purpose: str, related: str | None
    ) -> str:
        meta = {"friend": label, "purpose": purpose, "inbound_id": related}
        command = {
            "user_id": self.config.friends[label],
            "message": [{"type": "text", "data": {"text": f"{purpose} {self.challenge}"}}],
        }
        try:
            result = await session.call("send_private_msg", command)
        except ApiRejected as error:
            self.report("api_rejected", meta | {"retcode": error.retcode})
            return "rejected"
        except (
            TimeoutError,
            Disconnected,
            aiohttp.ClientConnectionError,
            asyncio.CancelledError,
        ) as error:
            self.report("api_outcome_unknown", meta | {"reason": type(error).__name__})
            if isinstance(error, asyncio.CancelledError):
                raise
            return "unknown"
        message_id = result.get("message_id") if isinstance(result, dict) else None
        self.report(
            "api_ack",
            meta
            | {
                "outbound_id": self.tag("outbound", message_id)
                if type(message_id) is int
                else None,
                "client_delivery": "unverified",
            },
        )
        return "ack"

    async def run(
        self,
        *,
        duration: float,
        api_timeout: float,
        active_to: str | None = None,
        heartbeat: float = 15,
        reconnect_delay: float = 1,
    ):
        headers = {"Authorization": f"Bearer {self.config.token.get_secret_value()}"}

        # Reject redirects before following an upgrade that carries the bearer token.
        trace = aiohttp.TraceConfig()

        async def reject_redirect(_session, _context, params):
            raise ProbeError(f"gateway redirected handshake (HTTP {params.response.status})")

        trace.on_request_redirect.append(reject_redirect)
        try:
            async with (
                asyncio.timeout(duration),
                aiohttp.ClientSession(
                    timeout=aiohttp.ClientTimeout(total=None, connect=5),
                    trust_env=False,
                    trace_configs=[trace],
                ) as client,
            ):
                while True:
                    try:
                        async with client.ws_connect(
                            self.config.endpoint,
                            headers=headers,
                            heartbeat=heartbeat,
                            max_msg_size=2**20,
                        ) as socket:
                            session = OneBotSession(socket, api_timeout, self.report)
                            await self.verify(session)
                            if active_to and not self.active_attempted:
                                self.active_attempted = True
                                self.active_result = "unknown"
                                self.active_result = await self.send_once(
                                    session, active_to, "active-check", None
                                )
                            while True:
                                event = await session.next_event()
                                match = self.match(event)
                                if not match:
                                    continue
                                label, message_id = match
                                if label in self.tested:
                                    continue
                                self.tested[label] = "unknown"
                                tag = self.tag(f"inbound:{label}", message_id)
                                self.report(
                                    "friend_message",
                                    {"friend": label, "message_id": tag, "sub_type": "friend"},
                                )
                                self.tested[label] = await self.send_once(
                                    session, label, "pong", tag
                                )
                    except aiohttp.WSServerHandshakeError as error:
                        raise ProbeError(
                            f"gateway rejected WebSocket upgrade (HTTP {error.status})"
                        ) from None
                    except (Disconnected, TimeoutError, aiohttp.ClientConnectionError) as error:
                        self.report("reconnect", {"reason": type(error).__name__})
                        await asyncio.sleep(reconnect_delay)
        except TimeoutError:
            pass
        finally:
            self.report(
                "summary",
                {
                    "connections": self.connections,
                    "api_outcomes": self.tested,
                    "active_api_outcome": self.active_result,
                    "client_delivery": "requires phone confirmation",
                },
            )


def main() -> int:
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument(
        "--config", type=Path, required=True, help="0600 private JSON, outside the repository"
    )
    parser.add_argument("--report", type=Path, required=True, help="new private JSONL file")
    parser.add_argument("--duration", type=int, choices=range(5, 601), default=180, metavar="5–600")
    parser.add_argument("--active-to", choices=LABELS)
    parser.add_argument(
        "--confirm-active",
        action="store_true",
        help="recipient explicitly agreed to one test message",
    )
    args = parser.parse_args()
    if bool(args.active_to) != args.confirm_active:
        parser.error("active test requires both --active-to and --confirm-active")
    os.umask(0o077)
    try:
        config = ProbeConfig.model_validate_json(read_private(args.config, limit=4096))
    except (OSError, ValueError):
        parser.error("invalid private config")
    challenge = secrets.token_hex(5)
    try:
        with args.report.open("x", encoding="utf-8") as stream:

            def report(event: str, fields: dict):
                row = {"time": datetime.now(UTC).isoformat(), "event": event} | fields
                print(json.dumps(row), file=stream, flush=True)
                print(json.dumps(row), flush=True)

            print(f"Each consenting friend sends exactly /ping {challenge}", flush=True)
            probe = Probe(config, challenge, report)
            try:
                asyncio.run(
                    probe.run(duration=args.duration, api_timeout=8, active_to=args.active_to)
                )
            except ApiRejected as error:
                report("handshake_api_rejected", {"retcode": error.retcode})
                return 1
            except ProbeError as error:
                report("probe_error", {"reason": str(error)})
                return 1
            return int(
                set(probe.tested) != set(LABELS)
                or set(probe.tested.values()) != {"ack"}
                or (args.active_to is not None and probe.active_result != "ack")
            )
    except FileExistsError:
        parser.error("report already exists")
    except KeyboardInterrupt:
        return 130


if __name__ == "__main__":
    raise SystemExit(main())
