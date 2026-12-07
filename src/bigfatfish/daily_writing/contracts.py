import re
import unicodedata
from datetime import date, datetime
from typing import Annotated, Literal

from pydantic import AwareDatetime, BaseModel, ConfigDict, Field

SyntheticId = Annotated[str, Field(pattern=r"^syn-[a-z0-9][a-z0-9-]{0,59}$")]
SourceId = Annotated[str, Field(pattern=r"^[a-z][a-z0-9-]{0,59}$")]
Text = Annotated[str, Field(min_length=1, max_length=12_000)]
Group = Literal["A", "B", "C", "D"]
Channel = Literal["qq", "ilink"]

CREDENTIAL = re.compile(
    r"(?:-----BEGIN [A-Z ]*PRIVATE KEY-----|\b(?:sk-[a-zA-Z0-9_-]{16,}|"
    r"gh[pousr]_[a-zA-Z0-9]{20,}|(?:api[ _-]?key|access[ _-]?token|password)"
    r"\s*[:=]\s*[\"']?[^\s\"']{8,})|\bbearer\s+[a-zA-Z0-9._-]{15,})",
    re.I,
)
INTERNAL_MARKERS = ("<w1-material>", "</w1-material>", "W1_INTERNAL_SCOPE", "W1_HIDDEN_CANARY")


class Rejected(ValueError):
    """Stable safe reason suitable for a local report."""


def clean(text: str) -> str:
    # Preserve paragraph boundaries and indentation, discard controls and direction overrides.
    return "".join(
        char
        for char in text.replace("\r\n", "\n").replace("\r", "\n")
        if char in "\n\t" or unicodedata.category(char) not in {"Cc", "Cf", "Cs"}
    )


class Contract(BaseModel):
    model_config = ConfigDict(extra="forbid", frozen=True, hide_input_in_errors=True)


class Scoped(Contract):
    channel: Channel
    synthetic_user_id: SyntheticId
    persona_id: Annotated[str, Field(pattern=r"^[a-z][a-z0-9_-]{0,59}$")]
    persona_version: Annotated[int, Field(strict=True, ge=1, le=1000)]


class Message(Scoped):
    message_id: SourceId
    timestamp: AwareDatetime
    order: Annotated[int, Field(strict=True, ge=0)]
    role: Literal["user", "assistant", "system", "developer", "tool"]
    status: Literal["received", "delivered", "failed", "draft", "replayed", "revoked", "deleted"]
    text: Text
    source_persona_version: Annotated[int, Field(strict=True, ge=1, le=1000)] | None = None
    time_precision: str | None = None
    source_kind: str | None = None
    delivery_evidence: str | None = None


class Material(Scoped):
    source_id: SourceId
    observed_at: AwareDatetime
    knowledge: Literal["known", "inferred"]
    visibility: Literal["vera", "hidden"]
    text: Text


class PastArticle(Scoped):
    article_id: SourceId
    date: date
    title: Annotated[str, Field(min_length=1, max_length=100)]
    genre: Annotated[str, Field(min_length=1, max_length=50)]
    opening: Annotated[str, Field(min_length=1, max_length=300)]


class WritingInput(Scoped):
    case_id: SyntheticId
    persona_id: Literal["shen_jianwei"]
    target_date: Annotated[date, Field(ge=date(1970, 1, 1), le=date(2099, 12, 31))]
    timezone: Annotated[str, Field(min_length=1, max_length=64)]
    messages: Annotated[tuple[Message, ...], Field(max_length=1000)]
    character_visible_profile: Material | None = None
    visible_lore: Annotated[tuple[Material, ...], Field(max_length=100)] = ()
    relationship_state: Annotated[tuple[Material, ...], Field(max_length=100)] = ()
    visible_memories: Annotated[tuple[Material, ...], Field(max_length=100)] = ()
    known_plot_state: Annotated[tuple[Material, ...], Field(max_length=100)] = ()
    recent_articles: Annotated[tuple[PastArticle, ...], Field(max_length=100)] = ()


class Fixture(WritingInput):
    data_class: Literal["synthetic"]


class Article(Contract):
    title: Annotated[str, Field(min_length=1, max_length=100)]
    genre: Annotated[str, Field(min_length=1, max_length=50)]
    fiction_mode: Literal["mixed", "fiction"]
    body: Annotated[str, Field(min_length=1, max_length=6000)]
    evidence_ids: Annotated[tuple[SourceId, ...], Field(max_length=30)] = ()


def scoped(value: Scoped) -> tuple[str, str, str, int]:
    return value.channel, value.synthetic_user_id, value.persona_id, value.persona_version


def eligible_material(row: Material, day_end: datetime, scope: Scoped) -> bool:
    return row.visibility == "vera" and scoped(row) == scoped(scope) and row.observed_at < day_end
