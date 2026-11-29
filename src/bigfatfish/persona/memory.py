import hashlib
import json
import re
import time
import unicodedata
from dataclasses import dataclass
from typing import TYPE_CHECKING

from pydantic import Field

from .config import Config
from .knowledge import ALIASES, FOLLOWUP, KnowledgeIndex, tokenize

if TYPE_CHECKING:
    from ..store import Store

DAY = 86400
RETENTION = {"event": 60 * DAY, "reflection": 30 * DAY, "work": 3 * DAY}
MAX_MEMORY = 500
PAGE_SIZE = 6
SENSITIVE = re.compile(
    r"密码|口令|验证码|身份证|银行卡|信用卡|病历|诊断结果|家庭住址|"
    r"(?i:password|passport|api[ _-]?key|bearer|credit[ _-]?card)|"
    r"[\w.+-]+@[\w.-]+\.[A-Za-z]{2,}|"
    r"(?<!\d)(?:\+?\d[ .-]?){8,}(?!\d)|-----BEGIN",
)
MEMORY_KEY = re.compile(r"^[\w-]{1,32}$")


def clean(value: str) -> str:
    return " ".join(unicodedata.normalize("NFKC", value).split()).casefold()


def allowed_memory(value: str) -> bool:
    return bool(value.strip() and len(value) <= MAX_MEMORY and not SENSITIVE.search(clean(value)))


def digest(value: str) -> str:
    return hashlib.sha256(clean(value).encode()).hexdigest()


class Evidence(Config):
    turn: int = Field(ge=1)
    quote: str = Field(min_length=4, max_length=160)


class Candidate(Config):
    content: str = Field(min_length=3, max_length=MAX_MEMORY)
    sources: list[Evidence] = Field(min_length=1, max_length=4)


@dataclass(frozen=True)
class Item:
    id: int
    kind: str
    content: str
    key: str
    created: int
    pinned: bool
    provenance: str


class MemoryBook:
    def __init__(self, store: "Store") -> None:
        self.store = store

    async def _consent(self, user: str) -> bool:
        async with self.store.db.execute(
            "SELECT consent,state FROM users WHERE id=?", (user,)
        ) as rows:
            actor = await rows.fetchone()
        return bool(actor and actor[0] and actor[1] != "blocked")

    async def _insert(
        self,
        user,
        persona,
        version,
        kind,
        content,
        provenance,
        sources,
        *,
        key="",
        pinned=False,
        supersedes=None,
    ) -> int | None:
        now = int(time.time())
        expiry = now + RETENTION[kind] if kind in RETENTION else None
        async with self.store.db.execute(
            "INSERT OR IGNORE INTO memory_items "
            "(user_id,persona_id,persona_version,kind,content,fact_key,digest,provenance,sources,"
            "created,expires,pinned,supersedes_id) VALUES (?,?,?,?,?,?,?,?,?,?,?,?,?)",
            (
                user,
                persona,
                version,
                kind,
                content,
                key,
                digest(content),
                provenance,
                json.dumps(sources, ensure_ascii=False),
                now,
                expiry,
                pinned,
                supersedes,
            ),
        ) as result:
            return result.lastrowid if result.rowcount == 1 else None

    async def rows(self, user: str, persona: str, *, offset=0, limit=PAGE_SIZE) -> list[Item]:
        rows = await self.store._rows(
            "SELECT id,kind,content,fact_key,created,pinned,provenance FROM memory_items "
            "WHERE user_id=? AND persona_id=? AND (pinned=1 OR expires IS NULL OR expires>?) "
            "ORDER BY pinned DESC,id DESC LIMIT ? OFFSET ?",
            (user, persona, int(time.time()), limit, offset),
        )
        return [Item(*row) for row in rows]

    async def recall(
        self,
        user: str,
        persona: str,
        query: str,
        history: list[tuple[int, str, str]],
    ) -> list[Item]:
        # Candidate loading and ranking run inside one user's persona namespace.
        candidates = await self.rows(user, persona, limit=240)
        aliases = ALIASES | {
            "代号": ("暗号", "记住的名字", "专属称呼"),
            "偏好": ("爱喝", "爱用", "平时喜欢", "更习惯"),
        }
        scoped_query = query
        if history and len(query) < 24 and FOLLOWUP.search(query.strip()):
            scoped_query += " " + history[-1][1]
        terms = tokenize(KnowledgeIndex._expand(scoped_query, aliases))
        priority = {"fact": 3, "event": 1, "reflection": 0, "work": 1, "legacy": 0}
        ranking = []
        for item in candidates:
            overlap = len(
                terms.keys()
                & tokenize(KnowledgeIndex._expand(item.key + " " + item.content, aliases)).keys()
            )
            if overlap or item.pinned:
                ranking.append(
                    (
                        30 * item.pinned + 4 * overlap + priority[item.kind],
                        item.created,
                        item.id,
                        item,
                    )
                )
        return [row[-1] for row in sorted(ranking, key=lambda row: row[:3], reverse=True)[:10]]

    async def remember(self, user, persona, version, value, source="", *, pinned=False):
        value = value.strip()
        key, separator, text = value.partition("=")
        key = clean(key) if separator else ""
        text = text.strip() if separator else value
        if (
            separator and (not MEMORY_KEY.fullmatch(key) or SENSITIVE.search(key))
        ) or not allowed_memory(text):
            return "记忆文字不符合要求。可填写简短的非敏感内容，格式 /remember [键=]内容。"
        async with self.store.transaction():
            if not await self._consent(user):
                return "请先阅读说明并完成存储同意。"
            async with self.store.db.execute(
                "SELECT id,content,fact_key FROM memory_items WHERE user_id=? AND persona_id=? "
                "AND kind='fact' AND (digest=? OR (fact_key<>'' AND fact_key=?))",
                (user, persona, digest(text), key),
            ) as rows:
                existing = await rows.fetchall()
            for item_id, old, previous_key in existing:
                if key and key == previous_key and digest(text) != digest(old):
                    return f"键已存在且内容不同。请用 /memory correct {item_id} 新内容。"
            if existing:
                return f"这条记忆已存在，编号 {existing[0][0]}。"
            item = await self._insert(
                user,
                persona,
                version,
                "fact",
                text,
                "user_stated",
                [source] if source else [],
                key=key,
                pinned=pinned,
            )
            return f"已记住。编号 {item}。"

    async def change(self, user, persona, version, action, item_id, value="", source=""):
        if action == "correct" and not allowed_memory(value):
            return "请提供简短的非敏感更正内容。"
        async with self.store.transaction():
            if not await self._consent(user):
                return "请先阅读说明并完成存储同意。"
            scope = (user, persona)
            async with self.store.db.execute(
                "SELECT kind,content,fact_key,pinned FROM memory_items "
                "WHERE user_id=? AND persona_id=? AND id=? AND (pinned=1 OR expires IS NULL OR expires>?)",
                (*scope, item_id, int(time.time())),
            ) as rows:
                row = await rows.fetchone()
            if not row:
                return "当前人格没有这个有效记忆编号。"
            kind, content, key, pinned = row
            if action in {"pin", "unpin"}:
                if kind in {"reflection", "legacy"} and action == "pin":
                    return "推断或旧摘要不能直接固定。请用 /remember 记录你确认的内容。"
                await self.store.db.execute(
                    "UPDATE memory_items SET pinned=? WHERE user_id=? AND persona_id=? AND id=?",
                    (action == "pin", *scope, item_id),
                )
                return "已固定。" if action == "pin" else "已取消固定。"
            if action == "correct" and kind != "fact":
                return "请删除旧条目，再用 /remember 记录经你确认的事实。"
            if action not in {"correct", "delete"}:
                return "未知记忆操作。"
            if action == "correct" and digest(content) == digest(value):
                return "该事实未改变。"
            if action == "correct":
                async with self.store.db.execute(
                    "SELECT id FROM memory_items WHERE user_id=? AND persona_id=? "
                    "AND kind='fact' AND digest=? AND id<>?",
                    (*scope, digest(value), item_id),
                ) as rows:
                    if await rows.fetchone():
                        return "相同事实已存在。请先处理重复条目。"
            # Generated answers and summaries can repeat deleted facts without retaining their IDs.
            # Clear this persona's transitive conversation data rather than guessing which text is safe.
            await self.store.db.execute(
                "DELETE FROM memory_items WHERE user_id=? AND persona_id=? AND "
                "(id=? OR kind<>'fact' OR instr(lower(content),lower(?))>0)",
                (*scope, item_id, content),
            )
            for table in ("turns", "memory", "persona_state", "narrative_state"):
                await self.store.db.execute(
                    f"DELETE FROM {table} WHERE user_id=? AND persona_id=?", scope
                )
            if action == "correct":
                new = await self._insert(
                    user,
                    persona,
                    version,
                    "fact",
                    value,
                    "user_stated",
                    [source] if source else [],
                    key=key,
                    pinned=bool(pinned),
                    supersedes=item_id,
                )
                return f"已更正为编号 {new}，并清理此人格的相关对话与衍生状态。"
            return "已删除，并清理此人格的相关对话与衍生状态。"

    async def prune(self, user, persona) -> None:
        await self.store._write(
            "DELETE FROM memory_items WHERE user_id=? AND persona_id=? AND pinned=0 AND expires<=?",
            (user, persona, int(time.time())),
        )
