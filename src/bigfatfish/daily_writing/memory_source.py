"""Select literary evidence from existing memory with a live source chain."""

import json
from collections import Counter, defaultdict
from dataclasses import dataclass

from ..store import fingerprint
from .contracts import CREDENTIAL, INTERNAL_MARKERS, clean
from .skill import digest
from .sources import SourceSet
from .storage import ROLE

CLASSIFICATION = {
    ("fact", "user_stated"): "stated",
    ("event", "observed_interaction"): "observed",
    ("event", "shared_topic"): "topic",
    ("event", "agreement"): "planned",
    ("event", "unresolved"): "unresolved",
    ("event", "fictional_event"): "fictional",
    ("event", "habit"): "inferred",
    ("reflection", "model_inference"): "inferred",
    ("reflection", "belief"): "inferred",
}


@dataclass(frozen=True)
class MemoryEvidence:
    identifier: str
    text: str
    category: str
    version: int
    later: bool

    def packet(self):
        return dict(
            id=self.identifier,
            summary=self.text,
            category=self.category,
            persona_version=self.version,
            later_archive=self.later,
        )


async def read_memory(store, window, chat, now, vault=None):
    chat_by_id = {item.source: item for item in chat}
    tasks = await store._rows(
        """SELECT id,message_key,coalesce(batch_id,id),created FROM inbound_tasks
           WHERE user_scope=? AND channel=? AND generation=? AND persona_id=?
             AND created>=? AND created<?""",
        (
            window.scope,
            window.channel,
            window.generation,
            ROLE,
            window.start - 86400,
            window.cutoff + 86400,
        ),
    )
    batches = defaultdict(list)
    for task in tasks:
        batches[task[2]].append(task)
    origins = {fingerprint(task[1]): task[2] for task in tasks}
    rows = await store._rows(
        """SELECT m.id,m.kind,m.content,m.provenance,m.sources,m.created,m.expires,m.persona_version,
                  e.id,e.created,e.origin_hash,e.persona_version
           FROM (SELECT * FROM memory_items WHERE user_id=? AND persona_id=?
                 AND kind IN ('event','fact','reflection') AND created>=?
                 ORDER BY id DESC LIMIT 250) m
           LEFT JOIN memory_sources ms ON ms.memory_id=m.id
           LEFT JOIN conversation_events e ON e.id=ms.event_id AND e.user_id=m.user_id
                  AND e.persona_id=m.persona_id
           ORDER BY m.id,e.id""",
        (window.scope, ROLE, window.start),
    )
    groups = defaultdict(list)
    for item in rows:
        groups[item[0]].append(item)
    counts = Counter()
    selected = {}
    events_used = set()
    source_rows = set()
    for memory_id, group in groups.items():
        _, kind, text, provenance, original, created, expires, version, *_ = group[0]
        category = CLASSIFICATION.get((kind, provenance))
        if not category or not isinstance(version, int) or not 0 < version <= window.version:
            counts["unsupported_memory"] += 1
            continue
        if created > now or (expires is not None and expires <= now):
            counts["memory_expired"] += 1
            continue
        try:
            expected = json.loads(original)
            if type(expected) is not list or any(not isinstance(key, str) for key in expected):
                expected = []
        except (TypeError, ValueError):
            expected = []
        if not expected or set(expected) != {item[8] for item in group}:
            counts["source_missing"] += 1
            continue
        evidence = {}
        for event in group:
            identifier, recorded, origin, source_version = event[8:]
            members = batches.get(origins.get(origin), ())
            if not (
                members
                and window.start <= recorded < window.cutoff
                and isinstance(source_version, int)
                and 0 < source_version <= version
            ):
                break
            for task in members:
                capture = chat_by_id.get("u:" + task[0])
                if not capture or capture.version != source_version or capture.stamp != task[3]:
                    break
                evidence[capture.source] = capture
            else:
                continue
            break
        else:
            summary = clean(text).strip()
            if (
                not summary
                or len(summary) > 240
                or "\n" in summary
                or CREDENTIAL.search(summary)
                or any(marker in summary for marker in INTERNAL_MARKERS)
                or (vault and vault.protects(summary))
            ):
                counts["unsafe_memory"] += 1
                continue
            # Observed events can be whole user sentences, substrings, or a list of snippets.
            # Explicit facts keep a short stated value, never a complete message.
            normalized = "".join(summary.split()).strip("。！？!?.")
            raw = ["".join(item.body.split()).strip("。！？!?.") for item in evidence.values()]
            if any(
                normalized == original
                or (
                    min(len(normalized), len(original)) >= 8
                    and (normalized in original or original in normalized)
                    and kind != "fact"
                )
                for original in raw
            ) or (kind == "fact" and len(summary) > 72):
                counts["verbatim_memory"] += 1
                continue
            signature = (category, summary)
            entry = selected.get(signature)
            if entry is None and len(selected) >= 24:
                counts["omitted_memory"] += 1
                continue
            if entry is None:
                entry = (
                    MemoryEvidence(
                        f"memory-{len(selected)}",
                        summary,
                        category,
                        version,
                        created >= window.cutoff,
                    ),
                    [],
                )
                selected[signature] = entry
            entry[1].append(
                (
                    memory_id,
                    created,
                    expires,
                    version,
                    tuple(sorted(expected)),
                    tuple(sorted((item.metadata for item in evidence.values()))),
                )
            )
            events_used.update(expected)
            source_rows.update(evidence)
            continue
        counts["source_outside_window_or_unavailable"] += 1
    entries = tuple(item for item, _ in selected.values())
    metadata = tuple(
        (entry.identifier, entry.category, digest(entry.text.encode()), tuple(link))
        for entry, link in selected.values()
    )
    detail = dict(counts)
    detail.update(
        material=len(entries),
        events=sum(e.category != "inferred" for e in entries),
        reflections=sum(e.category == "inferred" for e in entries),
        source_events=len(events_used),
        source_messages=len(source_rows),
    )
    return SourceSet(
        "memory", entries, metadata, detail, len(source_rows) < sum(c.side == "user" for c in chat)
    )
