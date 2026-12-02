import re
from collections.abc import Awaitable, Callable

from pydantic import BaseModel, ConfigDict, Field

from .store import fingerprint

Reply = Callable[[str, int], Awaitable[None]]
TRUNCATION_NOTICE = "…（回复过长，已截断）"
STRUCTURED = re.compile(
    r"(?m)^(?:[ \t]*(?:`{3,}|~{3,}|> |\||#{1,6} )|[ \t]*(?:[-+*]|\d+[.)]) +|(?: {4}|\t)\S)"
)
PROTECTED = re.compile(
    r"(?i:https?://|www\.)[^\s<>\x00-\x1f\u3000-\u303f\uff00-\uffef\u3400-\u9fff\"“”]+"
    r"|`[^`\n]+`|“[^”]*”|‘[^’]*’|「[^」]*」|『[^』]*』|《[^》]*》|（[^）]*）"
    r"""|(?<!\w)"[^"\n]+"|(?<!\w)'[^'\n]+'(?!\w)"""
)
STOP = re.compile(r"[。！？!?]+[。！？!?….]*|\.{2,}[。！？!?….]*|\n+|\.")
ABBREVIATION = re.compile(
    r"\b(?:(?i:mr|ms|mrs|dr|prof|sr|jr|st|vs|etc|e\.g|i\.e|fig|no|approx)|(?:[A-Z]\.)*[A-Z])\.$"
)
EMOJI_SUFFIX = (
    r"(?:(?:[ \t]*\n)?[ \t]*(?:[\u2190-\u21ff\u2300-\u23ff\u2600-\u27bf\U0001f1e6-\U0001faff"
    r"\ufe0f\u200d\u20e3\U000e0020-\U000e007f]+|[0-9#*]\ufe0f?\u20e3))*"
)
BUBBLE_SUFFIX = re.compile(
    EMOJI_SUFFIX + r"(?:[ \t]*喵{1,4}(?:[。！？!?~～…]+|(?=$|\s)))?" + EMOJI_SUFFIX
)


class Message(BaseModel):
    model_config = ConfigDict(frozen=True)

    channel: str = Field(min_length=1, max_length=64)
    account: str = Field(min_length=1, max_length=256, repr=False)
    sender: str = Field(min_length=1, max_length=256, repr=False)
    message_id: str = Field(min_length=1, max_length=256, repr=False)
    text: str = Field(repr=False)
    reply: Reply = Field(exclude=True, repr=False)
    prepare: Callable[[list[str]], Awaitable[None]] | None = Field(
        default=None, exclude=True, repr=False
    )
    commit_plan: Callable[[dict], Awaitable[None]] | None = Field(
        default=None, exclude=True, repr=False
    )
    chunk_bytes: int = Field(1800, ge=16, le=4096)
    max_parts: int = Field(8, ge=1, le=20)

    @property
    def user(self) -> str:
        return fingerprint(self.channel, self.account, self.sender)[:32]

    @property
    def dedup_key(self) -> str:
        return fingerprint(self.channel, self.account, self.sender, self.message_id)


def split_text(text: str, limit: int, parts: int, *, preserve_capacity: bool = False) -> list[str]:
    chunks = []
    while text and len(chunks) < parts:
        encoded = text.encode()
        if len(encoded) <= limit:
            chunks.append(text)
            break
        if len(chunks) == parts - 1:
            suffix = TRUNCATION_NOTICE
            if len(suffix.encode()) > limit:
                suffix = "…"
            chunks.append(encoded[: limit - len(suffix.encode())].decode(errors="ignore") + suffix)
            break
        chunk = encoded[:limit].decode(errors="ignore")
        boundary = max(chunk.rfind("\n"), chunk.rfind("。") + 1, chunk.rfind(" ") + 1)
        remaining = (parts - len(chunks) - 1) * limit
        if boundary > len(chunk) // 2 and (
            not preserve_capacity or len(text[boundary:].lstrip().encode()) <= remaining
        ):
            chunk = chunk[:boundary]
        chunks.append(chunk)
        text = text[len(chunk) :].lstrip()
    return chunks


def sentence_chunks(text: str, limit: int, parts: int) -> list[str]:
    """Use sentence boundaries for chat, then enforce the existing channel limits."""
    body = text.strip()
    if not body:
        return []
    if STRUCTURED.search(body) or body.startswith(("{", "[")):
        return split_text(text, limit, parts, preserve_capacity=True)
    protected = iter(PROTECTED.finditer(body))
    span = next(protected, None)
    start = 0
    ends = []
    for mark in STOP.finditer(body):
        if mark.start() < start:
            continue
        while span and span.end() <= mark.start():
            span = next(protected, None)
        if span and span.start() <= mark.start() < span.end():
            continue
        if mark[0] == "." and (
            ABBREVIATION.search(body[max(start, mark.start() - 24) : mark.end()])
            or not re.match(r"(?:$|[ \t]+[A-Z\u3400-\u9fff]|\n)", body[mark.end() :])
        ):
            continue
        end = BUBBLE_SUFFIX.match(body, mark.end()).end()
        if re.search(r"\w", body[start : mark.start()]):
            ends.append(end)
            start = end
    if ends and not re.search(r"\w", body[ends[-1] :]):
        ends[-1] = len(body)
    elif not ends or ends[-1] < len(body):
        ends.append(len(body))
    if len(ends) > parts:
        balanced = balance_sentences(body, ends, limit, parts)
        if balanced:
            return [re.sub(r"(?<![。？！!?…])。$", "", chunk) or chunk for chunk in balanced]
    # Pack adjacent tail sentences into the remaining slots.
    chunks = []
    start = 0
    for end in ends[: parts - 1]:
        chunk = body[start:end].strip()
        if len(chunk.encode()) > limit:
            break
        available = (parts - len(chunks) - 1) * limit
        if len(body[end:].strip().encode()) > available:
            break
        chunks.append(chunk)
        start = end
    chunks.extend(
        split_text(body[start:].strip(), limit, parts - len(chunks), preserve_capacity=True)
    )
    return [re.sub(r"(?<![。？！!?…])。$", "", chunk) or chunk for chunk in chunks]


def balance_sentences(body: str, ends: list[int], limit: int, parts: int) -> list[str]:
    """Minimize the largest contiguous part while preserving each natural boundary."""

    def partition(bound: int) -> list[str]:
        cursor = 0
        start = 0
        result = []
        for index in range(parts):
            last = len(ends) - (parts - index - 1)
            end = cursor
            while end < last and len(body[start : ends[end]].strip().encode()) <= bound:
                end += 1
            if end == cursor:
                return []
            finish = ends[end - 1]
            result.append(body[start:finish].strip())
            start, cursor = finish, end
        return result if cursor == len(ends) else []

    best = partition(limit)
    if not best:
        return []
    low, high = 1, limit
    while low < high:
        mid = (low + high) // 2
        candidate = partition(mid)
        if candidate:
            best, high = candidate, mid
        else:
            low = mid + 1
    return best
