"""OneBot 11 forward WebSocket. The gateway owns all QQ credentials."""

import asyncio
import logging
from contextlib import suppress
from secrets import token_hex

import aiohttp

from ..messages import Message
from ..unified.channel import ChannelAdapter, CoreUnavailable, SendRejected, require_loopback

log = logging.getLogger(__name__)


class ProtocolError(Exception):
    pass


class Disconnected(Exception):
    pass


def text_event(packet: dict, bot_id: int) -> tuple[int, int, str] | None:
    sender = packet.get("user_id")
    event_id = packet.get("message_id")
    if (
        packet.get("post_type") != "message"
        or packet.get("message_type") != "private"
        or packet.get("sub_type") != "friend"
        or type(packet.get("self_id")) is not int
        or packet["self_id"] != bot_id
        or type(sender) is not int
        or sender <= 0
        or sender == bot_id
        or type(event_id) is not int
    ):
        return None
    segments = packet.get("message")
    if not isinstance(segments, list) or not 1 <= len(segments) <= 64:
        return None
    fragments = []
    count = 0
    for segment in segments:
        data = segment.get("data") if isinstance(segment, dict) else None
        if not isinstance(data, dict) or segment.get("type") != "text":
            return None
        text = data.get("text")
        if not isinstance(text, str):
            return None
        count += len(text)
        if count > 30_000:
            return None
        fragments.append(text)
    text = "".join(fragments).strip()
    return (sender, event_id, text) if text else None


class InboundBuffer:
    def __init__(self) -> None:
        self.connection: OneBotConnection | None = None
        self.waiting: asyncio.Queue[tuple[int, int, str]] = asyncio.Queue(maxsize=64)
        self.submitting: tuple[int, int, str] | None = None


class OneBotConnection:
    def __init__(
        self,
        socket: aiohttp.ClientWebSocketResponse,
        bot_id: int,
        *,
        timeout: float,
        buffer: InboundBuffer | None = None,
    ) -> None:
        self.socket = socket
        self.bot_id = bot_id
        self.timeout = timeout
        self.pending: dict[str, asyncio.Future[dict]] = {}
        self.buffer = buffer or InboundBuffer()

    async def read(self) -> None:
        try:
            async for frame in self.socket:
                if frame.type != aiohttp.WSMsgType.TEXT:
                    continue
                try:
                    packet = frame.json()
                except ValueError:
                    continue
                if not isinstance(packet, dict):
                    continue
                echo = packet.get("echo")
                if isinstance(echo, str) and (reply := self.pending.get(echo)) is not None:
                    if not reply.done():
                        reply.set_result(packet)
                elif (event := text_event(packet, self.bot_id)) is not None:
                    try:
                        self.buffer.waiting.put_nowait(event)
                    except asyncio.QueueFull:
                        raise Disconnected("onebot event queue overflow") from None
        finally:
            for reply in self.pending.values():
                if not reply.done():
                    reply.set_exception(Disconnected())

    async def request(self, action: str, params: dict, *, proactive=False) -> object:
        if self.socket.closed:
            raise Disconnected()
        echo = token_hex(16)
        pending = asyncio.get_running_loop().create_future()
        self.pending[echo] = pending
        try:
            async with asyncio.timeout(self.timeout):
                await self.socket.send_json({"action": action, "params": params, "echo": echo})
                result = await pending
        finally:
            self.pending.pop(echo, None)
            if pending.done() and not pending.cancelled():
                pending.exception()
        code = result.get("retcode")
        if result.get("status") != "ok" or type(code) is not int or code != 0:
            if proactive and (
                result.get("status") != "failed" or type(code) is not int or code <= 0
            ):
                raise ProtocolError("ambiguous OneBot response")
            raise SendRejected
        return result.get("data")

    async def verify(self) -> None:
        result = await self.request("get_login_info", {})
        if not isinstance(result, dict) or type(result.get("user_id")) is not int:
            raise ProtocolError("missing QQ login identity")
        if result["user_id"] != self.bot_id:
            raise ProtocolError("unexpected QQ account")
        result = await self.request("get_status", {})
        if not isinstance(result, dict) or result.get("online") is not True:
            raise Disconnected("QQ is offline")

    async def handle(self, adapter: ChannelAdapter) -> None:
        while True:
            if self.buffer.submitting is None:
                self.buffer.submitting = await self.buffer.waiting.get()
            sender, event_id, text = self.buffer.submitting
            try:
                receipt = await adapter.submit(self.message(sender, event_id, text))
            except CoreUnavailable:
                # Keep the verified socket and in-order admission buffer while Core restarts.
                await asyncio.sleep(0.5)
                continue
            self.buffer.submitting = None
            receipt.add_done_callback(self.report_processing)

    @staticmethod
    def report_processing(receipt: asyncio.Future[bool]) -> None:
        if receipt.cancelled():
            log.warning("onebot_message_cancelled")
        elif receipt.exception() is not None or not receipt.result():
            log.warning("onebot_message_not_completed")
        else:
            log.info("onebot_message_completed")

    def message(self, sender: int, event_id: int, text: str) -> Message:
        async def reply(content: str, _index: int) -> None:
            await self.send(sender, content)

        return Message(
            channel="qq",
            account=str(self.bot_id),
            sender=str(sender),
            message_id=str(event_id),
            text=text,
            reply=reply,
        )

    async def send(self, sender: int, content: str) -> None:
        active = self.buffer.connection
        if active is None:
            raise Disconnected()
        await active.request(
            "send_private_msg",
            {"user_id": sender, "message": [{"type": "text", "data": {"text": content}}]},
        )

    async def send_daily(self, sender: int, content: str) -> None:
        await self.request(
            "send_private_msg",
            {"user_id": sender, "message": [{"type": "text", "data": {"text": content}}]},
            proactive=True,
        )


async def run(
    url: str,
    token: str,
    bot_id: int,
    adapter: ChannelAdapter,
    stop: asyncio.Event,
    *,
    api_timeout: float = 12,
    reconnect_seconds: float = 2,
) -> None:
    require_loopback(url, "ws")
    if not token or not token.isascii() or any(c.isspace() for c in token) or bot_id <= 0:
        raise ValueError("无效的 OneBot 登录配置")
    trace = aiohttp.TraceConfig()
    buffer = InboundBuffer()

    async def reject_redirect(_session, _context, _params):
        raise ProtocolError("OneBot redirects are forbidden")

    trace.on_request_redirect.append(reject_redirect)
    async with aiohttp.ClientSession(
        trust_env=False,
        timeout=aiohttp.ClientTimeout(total=None, connect=5),
        trace_configs=[trace],
    ) as client:
        while not stop.is_set():
            try:
                await _connection(client, url, token, bot_id, adapter, stop, api_timeout, buffer)
            except aiohttp.WSServerHandshakeError as error:
                if error.status in {401, 403}:
                    raise ProtocolError("OneBot authentication rejected") from None
                log.warning("onebot_upgrade_failed", extra={"platform_code": error.status})
            except (Disconnected, TimeoutError, aiohttp.ClientError, SendRejected) as error:
                if hasattr(adapter, "error"):
                    adapter.error = "network"
                log.warning("onebot_disconnected", extra={"error_type": type(error).__name__})
            with suppress(TimeoutError):
                await asyncio.wait_for(stop.wait(), timeout=reconnect_seconds)


async def _connection(client, url, token, bot_id, adapter, stop, timeout, buffer) -> None:
    async with asyncio.timeout(6):
        socket = await client.ws_connect(
            url,
            headers={"Authorization": f"Bearer {token}"},
            heartbeat=20,
            max_msg_size=2**20,
        )
    async with socket:
        connection = OneBotConnection(socket, bot_id, timeout=timeout, buffer=buffer)
        reader = asyncio.create_task(connection.read())
        tasks = [reader]
        try:
            await connection.verify()
            buffer.connection = connection
            log.info("onebot_connected")
            if hasattr(adapter, "connection"):
                adapter.connection(True)
            tasks.extend(
                [asyncio.create_task(connection.handle(adapter)), asyncio.create_task(stop.wait())]
            )
            if hasattr(adapter, "restore_qq"):
                tasks.append(asyncio.create_task(adapter.restore_qq(bot_id, connection.send)))
            if hasattr(adapter, "deliver_daily_qq"):
                tasks.append(
                    asyncio.create_task(adapter.deliver_daily_qq(bot_id, connection.send_daily))
                )
            done, _ = await asyncio.wait(tasks, return_when=asyncio.FIRST_COMPLETED)
            for task in done:
                task.result()
        finally:
            buffer.connection = None
            if hasattr(adapter, "connection"):
                adapter.connection(False)
            for task in tasks:
                task.cancel()
            await asyncio.gather(*tasks, return_exceptions=True)
