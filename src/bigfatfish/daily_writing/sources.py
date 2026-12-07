"""Read-only evidence for one authorized writing window."""

from dataclasses import dataclass, field
from typing import Literal, NamedTuple

from .context import canonical
from .skill import digest
from .storage import ROLE

MaterialMode = Literal["chat", "memory", "literary"]


@dataclass(frozen=True)
class Window:
    scope: str
    channel: str
    account: str
    peer: str
    generation: str
    consent: str
    day: str
    zone: str
    start: float
    cutoff: float
    since: float
    model_since: float
    primary_key: str
    version: int

    @property
    def identity(self):
        return [
            self.scope,
            self.channel,
            self.account,
            self.peer,
            ROLE,
            self.generation,
            self.consent,
            self.day,
            self.zone,
            self.start,
            self.cutoff,
            self.version,
            self.since,
            self.model_since,
            self.primary_key,
        ]


class ChatSource(NamedTuple):
    source: str
    stamp: float
    side: str
    body: str
    version: int
    expires: float

    @property
    def metadata(self):
        return (
            self.source,
            self.stamp,
            self.side,
            self.version,
            self.expires,
            digest(self.body.encode()),
        )


@dataclass(frozen=True)
class SourceSet:
    mode: MaterialMode
    entries: tuple = field(repr=False)
    metadata: tuple
    counts: dict[str, int]
    partial: bool

    @property
    def fingerprint(self):
        return digest(canonical([self.mode, self.metadata]).encode())


async def chat_sources(store, window: Window, now, *, legacy_order=False):
    order = "rowid" if legacy_order else "source"
    rows = await store._rows(
        f"""SELECT m.source,m.stamp,m.side,m.body,m.version,m.expires FROM dw_material m
            JOIN dw_subscriptions s ON s.scope=m.scope AND s.revision=m.consent
            JOIN users u ON u.id=s.scope
            WHERE m.scope=? AND m.generation=? AND m.consent=? AND m.stamp>=?
              AND m.stamp<? AND m.expires>? AND s.channel=? AND s.account=? AND s.peer=? AND s.persona=?
              AND s.profile_key=? AND s.model_policy=4 AND s.model_since=? AND s.since=?
              AND u.consent=1 AND u.state='allowed'
              AND m.generation=coalesce((SELECT revision FROM data_generation WHERE user_id=m.scope),'')
              AND (m.stamp>=? OR (m.history=1 AND EXISTS(
                  SELECT 1 FROM dw_history h WHERE h.scope=m.scope AND h.consent=m.consent
                    AND h.generation=m.generation AND h.profile_key=s.profile_key
                    AND m.stamp>=h.start AND m.stamp<h.end)))
            ORDER BY m.stamp,m.{order} LIMIT 1001""",
        (
            window.scope,
            window.generation,
            window.consent,
            window.start,
            window.cutoff,
            now,
            window.channel,
            window.account,
            window.peer,
            ROLE,
            window.primary_key,
            window.model_since,
            window.since,
            max(window.start, window.since, window.model_since),
        ),
    )
    return tuple(ChatSource(*item) for item in rows)
