import asyncio
import json
import logging
import re
import time
from collections import deque
from contextlib import suppress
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
from ..files import atomic_write, private_dir, read_private
from ..messages import Message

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
    def __init__(self, http: httpx.Client) -> None:
        self.http = http

    def do(self, method, url, *, headers=None, body=None, timeout=15):
        response = self.http.request(
            method, url, headers={**APP_HEADERS, **(headers or {})}, content=body, timeout=timeout
        )
        if response.is_redirect:
            raise ValueError("微信返回了 HTTP 重定向")
        if response.is_success and urlsplit(url).path.endswith("/sendmessage"):
            if response.content:
                result = response.json()
                if result.get("ret") or result.get("errcode"):
                    raise APIError(ret=result.get("ret", 0), errcode=result.get("errcode", 0))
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
    http: httpx.Client, *, render=print_qrcode, read_pin=getpass, timeout: float = 480
) -> Credentials:
    deadline = time.monotonic() + timeout
    status = {}
    for _ in range(3):
        qr = (
            http.post(
                f"{DEFAULT_BASE_URL}/ilink/bot/get_bot_qrcode",
                params={"bot_type": "3"},
                headers={
                    **APP_HEADERS,
                    "AuthorizationType": "ilink_bot_token",
                    "X-WECHAT-UIN": random_wechat_uin(),
                },
                json={"local_token_list": []},
                timeout=15,
            )
            .raise_for_status()
            .json()
        )
        if not qr.get("qrcode") or not qr.get("qrcode_img_content"):
            raise ValueError("微信未返回可用二维码，请稍后重试或使用微信客服入口")
        render(qr["qrcode_img_content"])
        origin = DEFAULT_BASE_URL
        params = {"qrcode": qr["qrcode"]}
        scanned = False
        while time.monotonic() < deadline:
            try:
                status = (
                    http.get(
                        f"{origin}/ilink/bot/get_qrcode_status",
                        params=params,
                        headers=APP_HEADERS,
                        timeout=min(35, max(0.1, deadline - time.monotonic())),
                    )
                    .raise_for_status()
                    .json()
                )
            except (httpx.TransportError, httpx.HTTPStatusError):
                time.sleep(1)
                continue
            state = status.get("status", "")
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
    raise ValueError("微信扫码未完成。若平台要求异主实名授权，请使用微信客服入口。")


def login(root: Path, alias: str) -> Credentials:
    path = account_file(root, alias)
    with httpx.Client(follow_redirects=False) as http:
        account = authorize(http)
    for existing in root.glob("*.json"):
        if existing != path and read_credentials(existing).bot_id == account.bot_id:
            raise ValueError(f"该微信已绑定到别名 {existing.stem}")
    body = account.model_dump(exclude={"token"})
    body["token"] = account.token.get_secret_value()
    if path.exists() and read_credentials(path).bot_id != account.bot_id:
        raise ValueError("该别名已有其他微信账户，请使用新别名")
    atomic_write(path, json.dumps(body))
    return account


def inbound(account: str, client: Client, raw: WeixinMessage) -> Message | None:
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
        await asyncio.to_thread(client.send_text, raw.from_user_id, text, raw.context_token)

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
    account: str, client: Client, checkpoint: Path, dispatcher: Dispatcher, stop: asyncio.Event
) -> None:
    cursor = ""
    with suppress(FileNotFoundError):
        cursor = read_private(checkpoint)
    failures = 0
    connected = False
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

    try:
        while not stop.is_set():
            await flush(wait=len(pending) >= 3)
            try:
                response = await asyncio.to_thread(client.get_updates, cursor)
                if response.ret or response.errcode:
                    raise APIError(response.ret, response.errcode)
            except APIError as error:
                if error.is_session_expired():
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
                failures = 0
                receipts = []
                for raw in response.msgs:
                    message = inbound(account, client, raw)
                    if message is not None:
                        receipts.append(await dispatcher.submit(message))
                next_cursor = response.get_updates_buf or cursor
                if receipts or next_cursor != cursor:
                    pending.append((next_cursor, receipts))
                    cursor = next_cursor
                await flush()
                if not response.msgs:
                    await pause(stop, 0.25)
            if failures:
                log.warning(
                    "ilink_poll_retry",
                    extra={"attempt": failures, "account_alias": checkpoint.name},
                )
                await pause(stop, min(30, 2 ** min(failures, 5)))
    finally:
        await flush(wait=True)


async def run_account(
    path: Path, cursors: Path, dispatcher: Dispatcher, stop: asyncio.Event
) -> None:
    account = read_credentials(path)
    async with asyncio.TaskGroup() as group:
        with httpx.Client(follow_redirects=False) as http:
            client = Client(
                token=account.token.get_secret_value(),
                base_url=account.base_url,
                version=VERSION,
                http_doer=Transport(http),
            )
            task = group.create_task(
                poll(account.bot_id, client, cursors / path.stem, dispatcher, stop)
            )
            try:
                await task
            except OSError as error:
                log.error("ilink_account_stopped", extra={"error_type": type(error).__name__})
            finally:
                client.stop()


def accounts(root: Path) -> tuple[list[Path], Path]:
    path = private_dir(root / "ilink")
    cursors = private_dir(root / "ilink-cursors")
    files = sorted(path.glob("*.json"))
    identities = {read_credentials(file).bot_id for file in files}
    if len(identities) != len(files):
        raise ValueError("检测到重复绑定的微信账号")
    return files, cursors
