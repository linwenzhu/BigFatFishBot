import asyncio
import base64
import fcntl
import json
import logging
import os
import random
import re
import time
from collections import deque
from contextlib import suppress
from dataclasses import dataclass
from getpass import getpass
from pathlib import Path
from urllib.parse import urlsplit

import httpx
from openilink import APIError, Client, extract_text, print_qrcode
from openilink.client import DEFAULT_BASE_URL
from openilink.errors import HTTPError as SDKHTTPError
from openilink.helpers import random_wechat_uin
from openilink.http import Response
from openilink.types import MessageType, WeixinMessage
from pydantic import BaseModel, SecretStr, field_validator

from ..dispatcher import Dispatcher
from ..files import atomic_write, read_private
from ..messages import Message
from ..unified.channel import SendRejected
from .ilink_context import CONTEXT_AGE, PROACTIVE, SEND_INTERVAL, ContextCache
from .ilink_realname import AuthorizationError, authorize_owner

log = logging.getLogger(__name__)
VERSION = "3.0.0/BigFatFishBot-0.1"
APP_HEADERS = {"iLink-App-Id": "bot", "iLink-App-ClientVersion": str(3 << 16)}


def trusted_origin(value: str) -> str:
    url = urlsplit(value)
    if (
        url.scheme != "https"
        or not url.hostname
        or not url.hostname.endswith(".weixin.qq.com")
        or url.port not in {None, 443}
        or url.username
        or url.password
        or url.path not in {"", "/"}
        or url.query
        or url.fragment
    ):
        raise ValueError("微信服务地址须为微信官方 HTTPS 域名")
    return value.rstrip("/")


class Credentials(BaseModel):
    token: SecretStr
    bot_id: str
    user_id: str = ""
    base_url: str = DEFAULT_BASE_URL

    @field_validator("base_url")
    @classmethod
    def official_origin(cls, value: str) -> str:
        return trusted_origin(value)

    @field_validator("bot_id")
    @classmethod
    def nonempty_bot(cls, value: str) -> str:
        if not value or len(value) > 256:
            raise ValueError("微信账号标识缺失或无效")
        return value


class Transport:
    def __init__(self, http: httpx.Client, *, alias: str = "") -> None:
        self.http = http
        self.alias = alias

    def do(self, method, url, *, headers=None, body=None, timeout=15):
        response = self.http.request(
            method, url, headers={**APP_HEADERS, **(headers or {})}, content=body, timeout=timeout
        )
        if urlsplit(url).path.endswith("/sendmessage"):
            result = response.json() if response.is_success and response.content else {}
            ret = result.get("ret")
            error = result.get("errcode")
            log.info(
                "ilink_send_response",
                extra={
                    "account_alias": self.alias,
                    "http_status": response.status_code,
                    "platform_code": ret if type(ret) is int else None,
                    "platform_error_code": error if type(error) is int else None,
                    "has_message_id": bool(result.get("message_id")),
                },
            )
            if (
                PROACTIVE.get()
                and response.is_success
                and not (type(ret) is int or type(error) is int or result.get("message_id"))
            ):
                raise ValueError("ambiguous iLink response")
            if ret or error:
                raise APIError(ret=result.get("ret", 0), errcode=result.get("errcode", 0))
        if response.is_redirect:
            raise ValueError("微信返回了 HTTP 重定向")
        return Response(response.status_code, response.content)


def account_file(root: Path, alias: str) -> Path:
    if not re.fullmatch(r"[a-zA-Z0-9][a-zA-Z0-9_-]{0,31}", alias):
        raise ValueError("账号别名限 1–32 个英文字母、数字、下划线或连字符")
    return root / (alias + ".json")


def read_credentials(path: Path) -> Credentials:
    account = Credentials.model_validate_json(read_private(path))
    if not account.token.get_secret_value():
        raise ValueError("微信凭证为空")
    return account


def authorize(
    http: httpx.Client,
    *,
    render=print_qrcode,
    read_pin=getpass,
    timeout: float = 480,
    other_owner: bool = False,
    require_pin: bool = False,
) -> Credentials:
    ticket = authorize_owner(http, VERSION, render, timeout) if other_owner else None
    deadline = time.monotonic() + timeout
    body = {"local_token_list": []}
    if ticket:
        body["bot_spam_ticket"] = ticket.value
    if require_pin:
        body["bot_spam_business_data"] = base64.b64encode(b'{"verify_pin":1}').decode()
    for attempt in range(3):
        if ticket and ticket.expires - time.time() <= (60 if attempt else 0):
            raise AuthorizationError("实名授权票据已到期或即将到期，请从第一步重新开始。")
        qr = (
            http.post(
                f"{DEFAULT_BASE_URL}/ilink/bot/get_bot_qrcode",
                params={"bot_type": "3"},
                headers={
                    **APP_HEADERS,
                    "AuthorizationType": "ilink_bot_token",
                    "X-WECHAT-UIN": random_wechat_uin(),
                },
                json=body,
                timeout=15,
            )
            .raise_for_status()
            .json()
        )
        if not isinstance(qr, dict) or not all(
            isinstance(qr.get(key), str) and qr[key].strip()
            for key in ("qrcode", "qrcode_img_content")
        ):
            raise AuthorizationError("微信未返回可用二维码，请稍后重试或使用微信客服入口。")
        if other_owner:
            print("第 2 步：请由需要绑定的好友本人使用微信扫描此码并确认。", flush=True)
        render(qr["qrcode_img_content"])
        origin = DEFAULT_BASE_URL
        params = {"qrcode": qr["qrcode"]}
        scanned = False
        while time.monotonic() < deadline:
            if ticket and time.time() >= ticket.expires:
                raise AuthorizationError("实名授权票据已到期，请从第一步重新开始。")
            try:
                status = (
                    http.get(
                        f"{origin}/ilink/bot/get_qrcode_status",
                        params=params,
                        headers=APP_HEADERS,
                        timeout=min(
                            35,
                            max(
                                0.1,
                                min(
                                    deadline - time.monotonic(),
                                    ticket.expires - time.time() if ticket else 35,
                                ),
                            ),
                        ),
                    )
                    .raise_for_status()
                    .json()
                )
            except (httpx.TransportError, httpx.HTTPStatusError):
                time.sleep(1)
                continue
            if ticket and time.time() >= ticket.expires:
                raise AuthorizationError("实名授权票据已到期，请从第一步重新开始。")
            state = status.get("status") if isinstance(status, dict) else None
            if not isinstance(state, str):
                raise AuthorizationError("微信扫码接口返回无效状态。")
            if "need_verifycode" in state:
                pin = read_pin("输入手机微信显示的验证码：").strip()
                if not re.fullmatch(r"[0-9]{4,10}", pin):
                    raise ValueError("验证码必须是手机微信显示的数字")
                params["verify_code"] = pin
                continue
            if state == "scaned":
                params.pop("verify_code", None)
                if not scanned:
                    print("已扫码，请在手机上确认。")
                    scanned = True
            elif state == "scaned_but_redirect" and status.get("redirect_host"):
                origin = trusted_origin("https://" + status["redirect_host"])
                params.pop("verify_code", None)
            elif state == "confirmed":
                if not status.get("bot_token") or not status.get("ilink_bot_id"):
                    raise ValueError("微信确认完成但没有返回凭证")
                return Credentials(
                    token=status["bot_token"],
                    bot_id=status["ilink_bot_id"],
                    user_id=status.get("ilink_user_id", ""),
                    base_url=status.get("baseurl") or origin,
                )
            elif state == "binded_redirect":
                raise ValueError("微信提示账号已绑定，请检查现有授权")
            elif state in {"expired", "verify_code_blocked"}:
                break
            time.sleep(0.5)
        if time.monotonic() >= deadline:
            break
    raise AuthorizationError("微信扫码未完成，请重新开始。")


def login(
    root: Path, alias: str, *, other_owner: bool = False, require_pin: bool = False
) -> Credentials:
    path = account_file(root, alias)
    existing_account = read_credentials(path) if path.exists() else None
    with httpx.Client(follow_redirects=False) as http:
        if other_owner or require_pin:
            account = authorize(http, other_owner=other_owner, require_pin=require_pin)
        else:
            account = authorize(http)
    fd = os.open(root / ".write.lock", os.O_CREAT | os.O_RDWR | os.O_NOFOLLOW, 0o600)
    with os.fdopen(fd, "w") as stream:
        fcntl.flock(stream, fcntl.LOCK_EX)
        current = read_credentials(path) if path.exists() else None
        if current != existing_account:
            raise AuthorizationError("账号凭证已被另一进程更新，请重新开始。")
        for existing in root.glob("*.json"):
            if existing == path:
                continue
            peer = read_credentials(existing)
            if peer.bot_id == account.bot_id or (peer.user_id and peer.user_id == account.user_id):
                raise AuthorizationError(f"该微信已绑定到别名 {existing.stem}")
        if current and (
            current.bot_id != account.bot_id
            or (current.user_id and account.user_id and current.user_id != account.user_id)
        ):
            raise AuthorizationError("该别名已有其他微信账户，请使用新别名。")
        body = account.model_dump(exclude={"token"})
        body["token"] = account.token.get_secret_value()
        atomic_write(path, json.dumps(body))
    return account


def inbound(account: str, client: Client, raw: WeixinMessage, context=None) -> Message | None:
    if (
        raw.message_type != MessageType.USER
        or raw.group_id
        or raw.delete_time_ms
        or not raw.context_token
        or not raw.from_user_id
    ):
        return None
    key = raw.message_id or raw.client_id or raw.seq
    if not key:
        return None
    text = extract_text(raw)
    if not text:
        return None

    async def reply(text: str, _: int) -> None:
        try:
            if context is None:
                await asyncio.to_thread(client.send_text, raw.from_user_id, text, raw.context_token)
            else:
                await context.reply(client, raw.from_user_id, text, raw.context_token)
        except APIError:
            raise SendRejected from None

    return Message(
        channel="ilink",
        account=account,
        sender=raw.from_user_id,
        message_id=str(key),
        text=text,
        reply=reply,
    )


async def pause(stop: asyncio.Event, seconds: float) -> None:
    with suppress(TimeoutError):
        await asyncio.wait_for(stop.wait(), seconds)


async def poll(
    account: str,
    client: Client,
    checkpoint: Path,
    dispatcher: Dispatcher,
    stop: asyncio.Event,
    *,
    context: ContextCache | None = None,
) -> None:
    cursor = ""
    with suppress(FileNotFoundError):
        cursor = read_private(checkpoint)
    failures = 0
    connected = False
    expired = False
    pending: deque[tuple[str, list[asyncio.Future[bool]]]] = deque()

    async def flush(*, wait: bool = False) -> None:
        while pending:
            next_cursor, receipts = pending[0]
            if not wait and not all(receipt.done() for receipt in receipts):
                return
            if receipts and not all(await asyncio.gather(*receipts)):
                raise OSError("message processing failed before cursor checkpoint")
            atomic_write(checkpoint, next_cursor)
            pending.popleft()

    async def deliver():
        async def send(peer, text, witness):
            await context.proactive(client, peer, text, witness)

        while not stop.is_set():
            if context.online and not pending:
                try:
                    peers = context.fresh()
                    approved = await dispatcher.daily_contexts(account, peers)
                    if approved is not None:
                        context.revoked(peers, approved)
                        if context.clock() - context.last_send >= SEND_INTERVAL:
                            await dispatcher.daily_delivery(account, approved, send)
                except (httpx.HTTPError, ValueError, TypeError, KeyError):
                    pass
            await pause(stop, 2)

    proactive = asyncio.create_task(deliver()) if context else None
    try:
        while not stop.is_set():
            await flush(wait=len(pending) >= 3)
            try:
                response = await asyncio.to_thread(client.get_updates, cursor)
                if response.ret or response.errcode:
                    raise APIError(response.ret, response.errcode)
            except APIError as error:
                if error.is_session_expired():
                    if hasattr(dispatcher, "error"):
                        dispatcher.error = "expired"
                    expired = True
                    log.error("ilink_session_expired", extra={"account_alias": checkpoint.name})
                    return
                failures += 1
            except (OSError, httpx.HTTPError, SDKHTTPError, ValueError, TypeError):
                failures += 1
            else:
                if failures:
                    log.info(
                        "ilink_poll_recovered",
                        extra={"attempt": failures, "account_alias": checkpoint.name},
                    )
                elif not connected:
                    log.info("ilink_poll_connected", extra={"account_alias": checkpoint.name})
                connected = True
                if context:
                    context.online = True
                if hasattr(dispatcher, "connection"):
                    dispatcher.connection(True, account)
                failures = 0
                receipts = []
                for raw in response.msgs:
                    message = inbound(account, client, raw, context)
                    if message is not None:
                        if context:
                            context.observe(raw, message)
                        receipts.append(await dispatcher.submit(message))
                next_cursor = response.get_updates_buf or cursor
                if receipts or next_cursor != cursor:
                    pending.append((next_cursor, receipts))
                    cursor = next_cursor
                await flush()
                if not response.msgs:
                    await pause(stop, 0.25)
            if failures:
                if context:
                    context.online = False
                if hasattr(dispatcher, "error"):
                    dispatcher.error = "network"
                if hasattr(dispatcher, "connection"):
                    dispatcher.connection(False, account)
                log.warning(
                    "ilink_poll_retry",
                    extra={"attempt": failures, "account_alias": checkpoint.name},
                )
                await pause(stop, min(30, 2 ** min(failures, 5)))
    finally:
        if proactive:
            context.online = False
            proactive.cancel()
            await asyncio.gather(proactive, return_exceptions=True)
            context.values.clear()
        if hasattr(dispatcher, "connection"):
            dispatcher.connection(False, account)
        if not expired:
            await flush(wait=True)


async def run_account(
    path: Path,
    cursors: Path,
    dispatcher: Dispatcher,
    stop: asyncio.Event,
    *,
    credential: Credentials | None = None,
) -> None:
    account = credential if credential is not None else read_credentials(path)
    with httpx.Client(follow_redirects=False) as http:
        client = Client(
            token=account.token.get_secret_value(),
            base_url=account.base_url,
            version=VERSION,
            http_doer=Transport(http, alias=path.stem),
        )
        try:
            if hasattr(dispatcher, "daily_delivery"):
                context = ContextCache(
                    account.bot_id,
                    account.user_id,
                    max_age=int(os.getenv("BFF_ILINK_CONTEXT_SECONDS", str(CONTEXT_AGE))),
                )
                await poll(
                    account.bot_id, client, cursors / path.stem, dispatcher, stop, context=context
                )
            else:
                await poll(account.bot_id, client, cursors / path.stem, dispatcher, stop)
        finally:
            client.stop()


@dataclass
class RunningAccount:
    bot_id: str
    stop: asyncio.Event
    task: asyncio.Task


async def supervise_accounts(
    directory: Path,
    cursors: Path,
    dispatcher: Dispatcher,
    stop: asyncio.Event,
    *,
    interval: float = 2,
    alias: str = "",
) -> None:
    workers: dict[Path, RunningAccount] = {}
    attempted: dict[Path, tuple[int, int, int]] = {}

    async def run(path: Path, credential: Credentials, account_stop: asyncio.Event) -> None:
        failures = 0
        while not account_stop.is_set():
            started = time.monotonic()
            try:
                await run_account(path, cursors, dispatcher, account_stop, credential=credential)
            except (OSError, httpx.HTTPError, SDKHTTPError) as error:
                if account_stop.is_set():
                    return
                failures = 1 if time.monotonic() - started >= 60 else failures + 1
                wait = min(30, 0.5 * 2 ** min(failures, 6))
                log.warning(
                    "ilink_account_retry",
                    extra={
                        "account_alias": path.stem,
                        "error_type": type(error).__name__,
                        "attempt": failures,
                    },
                )
                await pause(account_stop, wait * random.uniform(0.75, 1.0))
            except Exception as error:
                log.error(
                    "ilink_account_stopped",
                    extra={"account_alias": path.stem, "error_type": type(error).__name__},
                )
                return
            else:
                # A completed poll is a revoked session or an explicit stop.
                return

    async with asyncio.TaskGroup() as group:
        try:
            while not stop.is_set():
                signatures = {}
                for path in sorted(directory.glob("*.json")):
                    if alias and path.stem != alias:
                        continue
                    try:
                        info = path.lstat()
                    except FileNotFoundError:
                        continue
                    signatures[path] = (info.st_ino, info.st_mtime_ns, info.st_size)
                if hasattr(dispatcher, "bindings"):
                    dispatcher.bindings = len(signatures)
                for path, worker in list(workers.items()):
                    if worker.task.done():
                        workers.pop(path)
                    elif signatures.get(path) != attempted.get(path):
                        worker.stop.set()
                for path in attempted.keys() - signatures.keys() - workers.keys():
                    attempted.pop(path)
                for path, revision in signatures.items():
                    if path in workers or attempted.get(path) == revision:
                        continue
                    try:
                        account_file(directory, path.stem)
                        credential = read_credentials(path)
                    except (OSError, ValueError) as error:
                        attempted[path] = revision
                        if hasattr(dispatcher, "error"):
                            dispatcher.error = "invalid"
                        log.error(
                            "ilink_account_invalid",
                            extra={
                                "account_alias": path.stem,
                                "error_type": type(error).__name__,
                            },
                        )
                        continue
                    if any(worker.bot_id == credential.bot_id for worker in workers.values()):
                        continue
                    attempted[path] = revision
                    account_stop = asyncio.Event()
                    workers[path] = RunningAccount(
                        credential.bot_id,
                        account_stop,
                        group.create_task(run(path, credential, account_stop)),
                    )
                await pause(stop, interval)
        finally:
            for worker in workers.values():
                worker.stop.set()
