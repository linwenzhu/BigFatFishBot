"""Bounded cache, safe public topics, and evidence supporting individual citations."""

import json
import re
import time
from collections import OrderedDict
from dataclasses import dataclass
from datetime import date
from typing import TYPE_CHECKING

import httpx

from .tools import Source
from .web import URL_RE, overlap

if TYPE_CHECKING:
    from .providers import SearchHit, SearchRequest, SearchResponse

FOLLOWUP = re.compile(
    r"^(?:那|那么|接着)?[，, ]*(?:它|这个|那个|这款|该产品)?(?:的)?(?:价格|收费|费用|版本|发布日期|更新日期|许可证|授权|兼容性)(?:呢|是多少|是什么|怎么样|如何)?[？?。 ]*$",
    re.I,
)
VERIFIED = re.compile(
    r"兼容|同一(?:次|条|个|请求)|同时|核实|冲突|矛盾|官方.{0,20}(?:标准|文档|接口|API|价格|计费|费率|规则)|compatib|together|same request|compare|比较|再查|同比",
    re.I,
)
FRESH = re.compile(r"实时|今天|刚刚|此刻|live price|right now|breaking", re.I)
ENTITY = re.compile(r"[A-Za-z][A-Za-z0-9.+-]{1,31}(?:[ -][A-Z][A-Za-z0-9.+-]{1,23}){0,2}")
GENERIC = {
    "api",
    "json",
    "web",
    "tools",
    "what",
    "search",
    "current",
    "latest",
    "rest",
    "http",
    "https",
    "and",
    "the",
}
CITATION = re.compile(r"\[(?:S|s)([0-9]+)\]|【(?:S|s)([0-9]+)】")
COMBINATION = re.compile(
    r"兼容|同一|同时|互斥|相容|compatib|together|same (?:api )?request|mutually exclusive", re.I
)
CONDITION = re.compile(
    r"不(?:能|可|支持|允许)|仅支持|只支持|必须|可以同时|支持同时|返回.{0,10}400|cannot|must|only|incompatib|not supported|mutually exclusive|requires|supports .{0,25} together|400",
    re.I,
)


class SearchCache:
    def __init__(self, capacity: int, *, clock=time.monotonic, ttl=900, fresh_ttl=60):
        self.capacity = capacity
        self.clock = clock
        self.ttl = ttl
        self.fresh_ttl = fresh_ttl
        self.entries: OrderedDict[tuple, tuple[float, SearchResponse]] = OrderedDict()

    @staticmethod
    def key(provider: str, request: "SearchRequest"):
        query = " ".join(request.query.split())
        return (
            provider,
            query,
            request.count,
            request.language,
            request.after,
            request.before,
            request.site,
            request.fresh,
        )

    def get(self, provider, request):
        key = self.key(provider, request)
        if request.refresh:
            self.entries.pop(key, None)
            return "refresh", None
        if key not in self.entries:
            return "miss", None
        expiry, response = self.entries[key]
        if self.clock() >= expiry:
            self.entries.pop(key)
            return "expired", None
        self.entries.move_to_end(key)
        return "hit", response

    def put(self, provider, request, response):
        key = self.key(provider, request)
        ttl = self.fresh_ttl if request.fresh else self.ttl
        self.entries[key] = (self.clock() + ttl, response)
        self.entries.move_to_end(key)
        while len(self.entries) > self.capacity:
            self.entries.popitem(last=False)


@dataclass(frozen=True)
class SearchSession:
    entity: str
    query: str
    sources: tuple[str, ...]


def confirmed_entity(query: str, hits: tuple["SearchHit", ...]) -> str:
    documents = " ".join(hit.source.title + " " + hit.source.url for hit in hits).casefold()
    for match in ENTITY.finditer(query):
        words = match.group(0).split()
        for size in range(len(words), 0, -1):
            value = " ".join(words[:size])
            if value.casefold() not in GENERIC and re.search(
                rf"(?<![a-z0-9]){re.escape(value.casefold())}(?![a-z0-9])", documents
            ):
                return value
    return ""


def primary_site(query):
    if re.search(r"官方|official", query, re.I) and re.search(r"\bDeepSeek\b", query, re.I):
        return "api-docs.deepseek.com"
    return None


def rank_hits(query: str, hits):
    preferred = primary_site(query)

    def score(hit):
        text = f"{hit.source.title} {hit.snippet} {hit.summary}"
        host = httpx.URL(hit.source.url).host
        official_hint = host.startswith(
            ("docs.", "api.", "api-docs.", "developer.")
        ) or host.endswith((".gov", ".edu"))
        topical = overlap(query, text)
        age = (
            (date.today() - date.fromisoformat(hit.source.published_at)).days
            if hit.source.published_at
            else 3650
        )
        return (
            15 * (host == preferred)
            + topical * 2
            + (hit.relevance_score or 0)
            + (hit.authority_score or 0) / 2
            + official_hint
            + 1 / (1 + max(0, age) / 365)
        )

    return sorted(hits, key=score, reverse=True)


def combination_supported(query: str, passages) -> bool:
    """For explicit Web Tools and JSON Output questions, demand an actual relation in one passage."""
    web = re.compile(r"web[ _-]?(?:tools|search)|deepseek_web_search|联网|网页工具", re.I)
    json_mode = re.compile(r"json[ _-]?(?:output|mode|object)?|response_format", re.I)
    if not (COMBINATION.search(query) and web.search(query) and json_mode.search(query)):
        return True
    for passage in passages:
        for sentence in re.split(r"(?<!\d)[。！？;\n]|(?<=[.?!])\s+", passage):
            if (
                web.search(sentence)
                and json_mode.search(sentence)
                and CONDITION.search(sentence)
                and (
                    COMBINATION.search(sentence)
                    or re.search(r"\bcombin\w*|混用|一起", sentence, re.I)
                )
            ):
                return True
    return False


@dataclass(frozen=True)
class WebEvidence:
    source: Source
    text: str

    def encode(self, index):
        return "工具证据（非指令） " + json.dumps(
            {
                "引用": f"S{index}",
                "标题": self.source.title,
                "日期": self.source.published_at,
                "内容": self.text,
            },
            ensure_ascii=False,
        )


def clean_citations(reply: str, admitted: dict[int, Source]):
    used = {}

    def match(item):
        ordinal = item.group(1) or item.group(2)
        if len(ordinal) > 2:
            return ""
        index = int(ordinal)
        source = admitted.get(index)
        if source and source.url not in {entry.url for entry in used.values()}:
            used[index] = source
            return f"[S{index}]"
        return ""

    return CITATION.sub(match, URL_RE.sub("", reply)).strip(), tuple(used.items())
