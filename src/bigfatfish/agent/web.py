"""Public evidence adapters. Local HTTP resolves once and connects to a vetted IP."""

import asyncio
import ipaddress
import re
import socket
import time
from datetime import date
from html.parser import HTMLParser
from urllib.parse import parse_qsl, unquote

import httpx

from ..persona.knowledge import tokenize
from .tools import Result, Source

URL_RE = re.compile(r'https?://[^\s<>"(){}\[\]，。？！；、）】]+', re.I)
IPV6_TRANSITION = tuple(
    ipaddress.IPv6Network(prefix)
    for prefix in ("64:ff9b::/96", "64:ff9b:1::/48", "2002::/16", "2001::/32")
)


def public_url(raw: str, *, display: bool = False) -> httpx.URL:
    if len(raw) > 400 or any(c.isspace() or ord(c) < 32 for c in raw) or "\\" in raw:
        raise ValueError
    try:
        url = httpx.URL(raw)
    except httpx.InvalidURL:
        raise ValueError from None
    if url.scheme not in {"http", "https"} or not url.host or url.userinfo:
        raise ValueError
    if url.port not in (None, 443 if url.scheme == "https" else 80):
        raise ValueError
    host = url.host.lower().strip(".")
    try:
        addr = ipaddress.ip_address(host)
    except ValueError:
        if not re.fullmatch(r"[a-zA-Z0-9.-]{1,253}", url.raw_host.decode()) or "." not in host:
            raise ValueError from None
        if host.endswith(
            (".local", ".localhost", ".internal", ".lan", ".home", ".test", ".invalid", ".onion")
        ):
            raise ValueError from None
    else:
        if not public_ip(addr):
            raise ValueError
    if re.search(
        r"(?:token|secret|passwd|apikey|oauth|private|admin|metadata|/Users/|/home/|%\w\w)",
        unquote(url.path),
        re.I,
    ):
        raise ValueError
    if display:
        if any(
            key not in {"tracking", "gclid", "fbclid"} and not key.startswith("utm_")
            for key, _ in parse_qsl(url.query.decode("ascii"), keep_blank_values=True)
        ):
            raise ValueError
        return url.copy_with(query=None, fragment=None)
    if url.query or url.fragment:
        raise ValueError
    return url


def public_ip(address) -> bool:
    if isinstance(address, ipaddress.IPv6Address) and address.ipv4_mapped:
        address = address.ipv4_mapped
    if isinstance(address, ipaddress.IPv6Address) and (
        address.scope_id
        or address.is_site_local
        or any(address in network for network in IPV6_TRANSITION)
    ):
        return False
    return address.is_global and not address.is_multicast and not address.is_reserved


async def resolve(host: str, port: int) -> str:
    info = await asyncio.get_running_loop().getaddrinfo(host, port, type=socket.SOCK_STREAM)
    addresses = list(dict.fromkeys(row[4][0] for row in info))
    if not addresses or any(not public_ip(ipaddress.ip_address(ip)) for ip in addresses):
        raise ValueError
    return next((ip for ip in addresses if ":" not in ip), addresses[0])


class ExtractText(HTMLParser):
    HIDDEN = {"script", "style", "noscript", "svg", "template", "iframe", "nav", "aside", "footer"}

    def __init__(self):
        super().__init__()
        self.ignore = 0
        self.parts = []
        self.main = []
        self.main_depth = 0
        self.title = []
        self.in_title = False

    def handle_starttag(self, tag, attrs):
        if tag in self.HIDDEN:
            self.ignore += 1
        if tag in {"main", "article"}:
            self.main_depth += 1
        if tag == "title":
            self.in_title = True
        if tag in {"p", "div", "h1", "h2", "h3", "li", "pre", "section"} and not self.ignore:
            self.parts.append("\n")
            if self.main_depth:
                self.main.append("\n")

    def handle_endtag(self, tag):
        if tag in self.HIDDEN and self.ignore:
            self.ignore -= 1
        if tag in {"main", "article"} and self.main_depth:
            self.main_depth -= 1
        if tag == "title":
            self.in_title = False

    def handle_data(self, data):
        if self.ignore:
            return
        data = " ".join(data.split())
        if data:
            (self.title if self.in_title else self.parts).append(data)
            if self.main_depth and not self.in_title:
                self.main.append(data)


def overlap(query: str, text: str) -> int:
    return len(set(tokenize(query)) & set(tokenize(text)))


def select_passages(text: str, query: str, *, limit: int = 1900) -> str:
    if not query:
        return text[:limit]
    paragraphs = [part.strip() for part in re.split(r"\n+|(?<=[。！？])", text) if part.strip()]
    chunks = [
        part[start : start + 650] for part in paragraphs for start in range(0, len(part), 550)
    ]
    ranked = sorted(enumerate(chunks), key=lambda pair: (-overlap(query, pair[1]), pair[0]))
    selected = []
    left = limit
    for _, part in ranked[:4]:
        if left <= 32:
            break
        selected.append(part[:left])
        left -= len(selected[-1]) + 1
    return "\n".join(selected)


async def read_page(raw: str, *, query: str = "", resolver=resolve, transport=None) -> Result:
    try:
        url = public_url(raw)
        # No cookies, proxy or credential headers propagate even between redirects.
        for _ in range(4):
            address = await resolver(url.host, url.port or (443 if url.scheme == "https" else 80))
            if not public_ip(ipaddress.ip_address(address)):
                return Result(error="unsafe_url")
            pinned = url.copy_with(host=address)
            async with httpx.AsyncClient(
                trust_env=False, follow_redirects=False, transport=transport
            ) as client:
                request = client.build_request(
                    "GET",
                    pinned,
                    headers={"Host": url.netloc.decode(), "Accept-Encoding": "identity"},
                    extensions={"sni_hostname": url.host},
                )
                response = await client.send(request, stream=True)
                try:
                    if response.is_redirect:
                        url = public_url(str(url.join(response.headers["location"])))
                        continue
                    if response.status_code != 200:
                        return Result(error="http_status")
                    media = response.headers.get("content-type", "").split(";", 1)[0].lower()
                    if (
                        media not in {"text/html", "text/plain", "text/markdown"}
                        or response.headers.get("content-encoding", "identity") != "identity"
                    ):
                        return Result(error="unsupported_content")
                    body = bytearray()
                    async for chunk in response.aiter_raw(chunk_size=8192):
                        body.extend(chunk)
                        if len(body) > 262144:
                            break
                    text = body[:262144].decode(response.encoding or "utf-8", errors="replace")
                    page = ExtractText()
                    if media == "text/html":
                        page.feed(text)
                        text = " ".join(page.main or page.parts).strip()
                    if not text.strip():
                        return Result(error="no_content")
                    source = Source(
                        title=(" ".join(URL_RE.sub("", " ".join(page.title)).split()) or url.host)[
                            :150
                        ],
                        url=str(url),
                        tool="read_url",
                        fetched_at=int(time.time()),
                    )
                    return Result(
                        select_passages(text, query),
                        (source,),
                        truncated=len(body) > 262144 or len(text) > 1900,
                    )
                finally:
                    await response.aclose()
        return Result(error="redirect_limit")
    except (ValueError, KeyError):
        return Result(error="unsafe_url")
    except (httpx.HTTPError, OSError, LookupError):
        return Result(error="upstream")


def search_entries(steps: tuple[dict, ...], count: int, after=None) -> Result:
    result = []
    excerpts = []
    seen = set()
    for step in steps:
        calls = step.get("calls")
        if not isinstance(calls, list):
            continue
        for call in calls[:5]:
            if (
                not isinstance(call, dict)
                or call.get("type") != "deepseek_web_search"
                or call.get("status") != "completed"
            ):
                continue
            entries = call.get("sources")
            if not isinstance(entries, list):
                continue
            for row in entries[:25]:
                if not isinstance(row, dict):
                    continue
                try:
                    url = str(public_url(str(row.get("url", "")), display=True))
                except (ValueError, httpx.InvalidURL):
                    continue
                if url in seen:
                    continue
                raw_date = row.get("published_at")
                try:
                    published = (
                        date.fromisoformat(raw_date[:10]) if isinstance(raw_date, str) else None
                    )
                except ValueError:
                    published = None
                if after and (not published or published < after):
                    continue
                seen.add(url)
                result.append(
                    Source(
                        title=(
                            " ".join(URL_RE.sub("", str(row.get("title") or "")).split())
                            or httpx.URL(url).host
                        )[:150],
                        url=url,
                        tool="web_search",
                        fetched_at=int(time.time()),
                        published_at=published.isoformat() if published else None,
                    )
                )
                excerpts.append(str(row.get("snippet") or "")[:320])
                if len(result) == count:
                    return Result(
                        "\n".join(
                            f"{r.title} · {s}" for r, s in zip(result, excerpts, strict=True)
                        ),
                        tuple(result),
                    )
    return Result(
        "\n".join(f"{r.title} · {s}" for r, s in zip(result, excerpts, strict=True)),
        tuple(result),
        error=None if result else "no_sources",
    )
