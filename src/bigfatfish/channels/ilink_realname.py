import re
import time
from collections.abc import Callable
from dataclasses import dataclass, field

import httpx

ENDPOINT = "https://weixin110.qq.com/security/acct/botrealnameverifycgi"


class AuthorizationError(ValueError):
    """An operator may use this message without seeing the private response."""


@dataclass(frozen=True)
class Ticket:
    value: str = field(repr=False)
    qr: str = field(repr=False)
    expires: float


def response_fields(http: httpx.Client, params: dict[str, str], timeout: float) -> dict:
    response = http.get(
        ENDPOINT,
        params=params,
        headers={"Accept": "application/json"},
        timeout=timeout,
        follow_redirects=False,
    ).raise_for_status()
    result = response.json()
    if (
        not isinstance(result, dict)
        or result.get("ret", 0) not in (0, "0")
        or result.get("errcode", 0) not in (0, "0")
    ):
        raise ValueError("invalid response")
    body = result.get("data")
    return body if isinstance(body, dict) else result


def fetch_ticket(http: httpx.Client, version: str, timeout: float = 10) -> Ticket:
    try:
        body = response_fields(http, {"step": "get_auth_url", "plugin_version": version}, timeout)
        value, qr, expire = body["bot_spam_ticket"], body["auth_url"], body["expire_time"]
        if (
            not isinstance(value, str)
            or not re.fullmatch(r"[0-9a-fA-F]{32}", value)
            or not isinstance(qr, str)
            or not qr.strip()
            or isinstance(expire, bool)
            or not isinstance(expire, (float, int, str))
            or (isinstance(expire, str) and not expire.isdecimal())
            or not time.time() < float(expire) < float("inf")
        ):
            raise ValueError("invalid ticket")
    except (KeyError, ValueError, httpx.HTTPError):
        raise AuthorizationError("未取得微信实名授权凭证。请检查网络和平台资格后重试。") from None
    return Ticket(value, qr, float(expire))


def authorize_owner(
    http: httpx.Client, version: str, render: Callable[[str], None], timeout: float = 480
) -> Ticket:
    start = time.monotonic()
    deadline = start + timeout
    for refresh in range(2):
        remaining = deadline - time.monotonic()
        if remaining <= 0:
            break
        ticket = fetch_ticket(http, version, min(10, remaining))
        print("第 1 步：请由机器人运营者本人使用已开通微信支付实名的微信扫此码。", flush=True)
        render(ticket.qr)
        while (remaining := min(deadline - time.monotonic(), ticket.expires - time.time())) > 0:
            try:
                body = response_fields(
                    http,
                    {"step": "query_auth_result", "bot_spam_ticket": ticket.value},
                    min(10, remaining),
                )
            except (ValueError, httpx.HTTPError):
                time.sleep(min(1, remaining))
                continue
            status = body.get("auth_status")
            if isinstance(status, bool) or status not in (0, 1, 2, 3, "0", "1", "2", "3"):
                raise AuthorizationError("微信实名核验返回未知状态，授权已停止。")
            if min(deadline - time.monotonic(), ticket.expires - time.time()) <= 0:
                break
            status = int(status)
            if status == 1:
                return ticket
            if status == 2:
                raise AuthorizationError("微信实名授权未通过。")
            if status == 3:
                if refresh:
                    raise AuthorizationError("微信实名授权票据无效，请重新开始。")
                break
            time.sleep(min(1, remaining))
        else:
            break
        if min(deadline - time.monotonic(), ticket.expires - time.time()) <= 0:
            break
    raise AuthorizationError("微信实名授权已超时，请重新开始。")
