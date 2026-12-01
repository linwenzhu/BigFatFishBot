from collections.abc import Awaitable, Callable

from pydantic import BaseModel, ConfigDict, Field

from .store import fingerprint

Reply = Callable[[str, int], Awaitable[None]]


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


def split_text(text: str, limit: int, parts: int) -> list[str]:
    chunks = []
    while text and len(chunks) < parts:
        encoded = text.encode()
        if len(encoded) <= limit:
            chunks.append(text)
            break
        if len(chunks) == parts - 1:
            suffix = "…（回复过长，已截断）"
            if len(suffix.encode()) > limit:
                suffix = "…"
            chunks.append(encoded[: limit - len(suffix.encode())].decode(errors="ignore") + suffix)
            break
        chunk = encoded[:limit].decode(errors="ignore")
        boundary = max(chunk.rfind("\n"), chunk.rfind("。") + 1, chunk.rfind(" ") + 1)
        if boundary > len(chunk) // 2:
            chunk = chunk[:boundary]
        chunks.append(chunk)
        text = text[len(chunk) :].lstrip()
    return chunks
