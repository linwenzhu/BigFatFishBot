import asyncio
import base64
import hashlib
import hmac
import json
import logging
import re
import time
from pathlib import Path
from xml.etree.ElementTree import ParseError

import httpx
from aiohttp import web
from cryptography.hazmat.primitives import padding
from cryptography.hazmat.primitives.ciphers import Cipher, algorithms, modes
from defusedxml.common import DefusedXmlException
from defusedxml.ElementTree import fromstring

from ..dispatcher import Dispatcher
from ..files import atomic_write, private_dir, read_state
from ..messages import Message
from ..settings import Settings
from ..store import fingerprint

log = logging.getLogger(__name__)
API = "https://qyapi.weixin.qq.com/cgi-bin"
AUTH_CODES = {40014, 41001, 42001}


class WeComError(Exception):
    def __init__(self, code: int) -> None:
        self.code = code
        super().__init__(f"WeCom code {code}")


class Callback:
    def __init__(self, token: str, aes_key: str, corp: str) -> None:
        if len(aes_key) != 43:
            raise ValueError("EncodingAESKey 必须是 43 个字符")
        self.key = base64.b64decode(aes_key + "=", validate=True)
        self.token = token
        self.receiver = corp.encode()

    def decrypt(self, params, encrypted: str) -> bytes:
        stamp = params["timestamp"]
        nonce = params["nonce"]
        signature = params["msg_signature"]
        if not re.fullmatch(r"[0-9]{1,12}", stamp) or abs(time.time() - int(stamp)) > 600:
            raise ValueError("invalid timestamp")
        if not re.fullmatch(r"[0-9a-f]{40}", signature) or len(nonce) > 128:
            raise ValueError("invalid signature fields")
        signed = "".join(sorted([self.token, stamp, nonce, encrypted])).encode()
        if not hmac.compare_digest(hashlib.sha1(signed).hexdigest(), signature):
            raise ValueError("invalid signature")
        ciphertext = base64.b64decode(encrypted, validate=True)
        decryptor = Cipher(algorithms.AES(self.key), modes.CBC(self.key[:16])).decryptor()
        plain_padded = decryptor.update(ciphertext) + decryptor.finalize()
        unpadder = padding.PKCS7(256).unpadder()
        plain = unpadder.update(plain_padded) + unpadder.finalize()
        length = int.from_bytes(plain[16:20], "big")
        end = 20 + length
        if end > len(plain) or not hmac.compare_digest(plain[end:], self.receiver):
            raise ValueError("invalid recipient")
        return plain[20:end]


class WeComAPI:
    def __init__(self, http: httpx.AsyncClient, corp: str, secret: str) -> None:
        self.http = http
        self.corp = corp
        self.secret = secret
        self.token = ""
        self.expiry = 0.0
        self.lock = asyncio.Lock()

    @staticmethod
    def result(response: httpx.Response) -> dict:
        response.raise_for_status()
        data = response.json()
        if data["errcode"]:
            raise WeComError(int(data["errcode"]))
        return data

    async def access_token(self, stale: str = "") -> str:
        async with self.lock:
            if self.token and self.token != stale and time.monotonic() < self.expiry:
                return self.token
            result = self.result(
                await self.http.get(
                    f"{API}/gettoken", params={"corpid": self.corp, "corpsecret": self.secret}
                )
            )
            self.token = result["access_token"]
            self.expiry = time.monotonic() + max(1, int(result.get("expires_in", 7200)) - 60)
            return self.token

    async def call(self, path: str, payload: dict) -> dict:
        token = await self.access_token()
        for attempt in range(2):
            try:
                return self.result(
                    await self.http.post(
                        f"{API}/kf/{path}", params={"access_token": token}, json=payload
                    )
                )
            except WeComError as error:
                if attempt or error.code not in AUTH_CODES:
                    raise
                token = await self.access_token(stale=token)
        raise AssertionError("unreachable")


class Inbox:
    def __init__(
        self, root: Path, account: str, api: WeComAPI, dispatcher: Dispatcher, stop: asyncio.Event
    ) -> None:
        self.path = root / (fingerprint(api.corp, account) + ".json")
        self.account = account
        self.api = api
        self.dispatcher = dispatcher
        self.stop = stop
        self.ready = asyncio.Event()
        self.state = read_state(self.path)
        if self.state.get("token"):
            self.ready.set()

    def update(self, **changes: str) -> None:
        state = self.state | changes
        atomic_write(self.path, json.dumps(state))
        self.state = state

    def notify(self, token: str) -> None:
        if token != self.state.get("token"):
            self.update(token=token)
            self.ready.set()

    def inbound(self, raw: dict) -> Message | None:
        if raw.get("open_kfid") != self.account or raw.get("origin") != 3:
            return None
        if raw.get("msgtype") != "text":
            return None
        user, key = raw.get("external_userid"), raw.get("msgid")
        text = (raw.get("text") or {}).get("content")
        if not all(isinstance(item, str) and item for item in (user, key, text)):
            return None

        async def reply(content: str, part: int) -> None:
            await self.api.call(
                "send_msg",
                {
                    "touser": user,
                    "open_kfid": self.account,
                    "msgtype": "text",
                    "msgid": fingerprint(self.account, user, key, str(part))[:32],
                    "text": {"content": content},
                },
            )

        return Message(
            channel="wecom",
            account=f"{self.api.corp}/{self.account}",
            sender=user,
            message_id=key,
            text=text,
            reply=reply,
            max_parts=5,
        )

    async def sync(self, token: str) -> None:
        cursor = self.state.get("cursor", "")
        while not self.stop.is_set():
            page = await self.api.call(
                "sync_msg",
                {
                    "cursor": cursor,
                    "token": token,
                    "limit": 100,
                    "open_kfid": self.account,
                },
            )
            next_cursor = page.get("next_cursor") or cursor
            has_more = bool(page.get("has_more"))
            if has_more and next_cursor == cursor:
                raise ValueError("pagination cursor did not advance")
            receipts = []
            for raw in page.get("msg_list") or []:
                message = self.inbound(raw)
                if message is not None:
                    receipts.append(await self.dispatcher.submit(message))
            if receipts and not all(await asyncio.gather(*receipts)):
                raise OSError("message processing failed before cursor checkpoint")
            if next_cursor != cursor:
                self.update(cursor=next_cursor)
            cursor = next_cursor
            if not has_more:
                if self.state.get("token") == token:
                    self.update(token="")
                return

    async def run(self) -> None:
        failures = 0
        while not self.stop.is_set():
            await self.ready.wait()
            self.ready.clear()
            token = self.state.get("token")
            if self.stop.is_set() or not token:
                continue
            try:
                await self.sync(token)
                failures = 0
            except (WeComError, httpx.HTTPError, ValueError, KeyError, OSError) as error:
                failures += 1
                fields = {"error_type": type(error).__name__}
                if isinstance(error, WeComError):
                    fields["platform_code"] = error.code
                log.warning("wecom_sync_retry", extra=fields)
                if self.state.get("token") == token:
                    try:
                        await asyncio.wait_for(self.ready.wait(), min(60, 2 ** min(6, failures)))
                    except TimeoutError:
                        self.ready.set()


def callback_app(callback: Callback, inboxes: dict[str, Inbox]) -> web.Application:
    async def handle(request: web.Request) -> web.Response:
        try:
            if request.method == "GET":
                echo = callback.decrypt(request.query, request.query["echostr"])
                return web.Response(body=echo, content_type="text/plain")
            envelope = fromstring(await request.read())
            decoded = callback.decrypt(request.query, envelope.findtext("Encrypt") or "")
            event = fromstring(decoded)
            if event.findtext("Event") == "kf_msg_or_event":
                inbox = inboxes.get(event.findtext("OpenKfId"))
                token = event.findtext("Token")
                if inbox is not None and token:
                    inbox.notify(token)
        except (ValueError, KeyError, ParseError, DefusedXmlException):
            return web.Response(status=403, text="invalid callback")
        except OSError:
            log.error("wecom_callback_state_write_failed")
            return web.Response(status=503, text="retry")
        return web.Response(text="success")

    app = web.Application(client_max_size=64 * 1024)
    app.router.add_get("/wecom/callback", handle, allow_head=False)
    app.router.add_post("/wecom/callback", handle)

    async def health(_: web.Request) -> web.Response:
        return web.Response(text="ok")

    app.router.add_get("/healthz", health)
    return app


def wecom_config(settings: Settings) -> Callback:
    if not (
        settings.wecom_corp_id
        and settings.wecom_secret
        and settings.wecom_callback_token
        and settings.wecom_encoding_aes_key
        and settings.wecom_account_ids
        and all(re.fullmatch(r"[a-zA-Z0-9_-]{1,128}", key) for key in settings.wecom_account_ids)
    ):
        raise ValueError("请配置企业 ID、客服 Secret、回调 Token、AES Key 和客服账号列表")
    return Callback(
        settings.wecom_callback_token.get_secret_value(),
        settings.wecom_encoding_aes_key.get_secret_value(),
        settings.wecom_corp_id,
    )


async def run(
    settings: Settings, dispatcher: Dispatcher, stop: asyncio.Event, *, ready=None
) -> None:
    callback = wecom_config(settings)
    state = private_dir(settings.data_dir / "wecom")
    async with httpx.AsyncClient(timeout=12, follow_redirects=False) as http:
        api = WeComAPI(http, settings.wecom_corp_id, settings.wecom_secret.get_secret_value())
        inboxes = {
            account: Inbox(state, account, api, dispatcher, stop)
            for account in settings.wecom_account_ids
        }
        server = web.AppRunner(callback_app(callback, inboxes), access_log=None)
        await server.setup()
        try:
            site = web.TCPSite(server, settings.wecom_listen_host, settings.wecom_listen_port)
            await site.start()
            if ready is not None:
                ready()
            async with asyncio.TaskGroup() as group:
                for inbox in inboxes.values():
                    group.create_task(inbox.run())
                await stop.wait()
                # Stop intake before waking sleeping workers so their HTTP client stays open.
                await site.stop()
                for inbox in inboxes.values():
                    inbox.ready.set()
        finally:
            await server.cleanup()
