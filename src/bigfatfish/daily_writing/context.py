import json
from collections import Counter
from dataclasses import dataclass
from datetime import datetime, time, timedelta, timezone
from zoneinfo import ZoneInfo, ZoneInfoNotFoundError

from openai.types.chat import ChatCompletionMessageParam

from ..budget import model_input_bound
from ..persona.memory import recall_terms
from .contracts import (
    CREDENTIAL,
    Group,
    Rejected,
    WritingInput,
    clean,
    eligible_material,
    scoped,
)
from .skill import digest, instructions

MAX_INPUT = 128_000
SECTIONS = ("visible_lore", "relationship_state", "visible_memories", "known_plot_state")
CONFIRMED = {"user": "received", "assistant": "delivered"}


def canonical(value) -> str:
    return json.dumps(value, ensure_ascii=False, sort_keys=True, separators=(",", ":"))


@dataclass(frozen=True)
class Prepared:
    article_id: str
    group: Group
    messages: tuple[ChatCompletionMessageParam, ...]
    prompt_hash: str | None
    input_bound: int
    evidence_ids: frozenset[str]
    scope_ids: frozenset[str]
    counts: dict[str, int]
    skip: str | None = None


def compact_chat(chat, budget):
    # Keep exchanges intact and rank distinct user vocabulary within each day segment.
    groups = []
    for item in chat:
        if item["speaker"] == "user":
            groups.append([item])
        elif groups:
            groups[-1].append(item)
    terms = [recall_terms(group[0]["text"]) for group in groups]
    frequency = Counter(term for vocabulary in terms for term in vocabulary)
    partitions = [list() for _ in range(min(6, len(groups)))]
    if not partitions:
        return []
    for index, vocabulary in enumerate(terms):
        score = sum(1 / frequency[term] for term in sorted(vocabulary))
        segment = index * len(partitions) // len(groups)
        partitions[segment].append((score, index))
    for segment in partitions:
        segment.sort(key=lambda pair: (-pair[0], pair[1]))
    ranked = sorted(
        (place, -score, index)
        for segment in partitions
        for place, (score, index) in enumerate(segment)
    )
    accepted = set()
    for _, _, index in ranked:
        cost = len(canonical(groups[index]).encode()) + 1
        if cost <= budget:
            accepted.add(index)
            budget -= cost
    return [item for index, group in enumerate(groups) if index in accepted for item in group]


def prepare(
    fixture: WritingInput, group: Group, *, input_limit: int = MAX_INPUT, compact=False
) -> Prepared:
    try:
        zone = ZoneInfo(fixture.timezone)
    except (ValueError, ZoneInfoNotFoundError) as exc:
        raise Rejected("invalid_timezone") from exc
    start = datetime.combine(fixture.target_date, time.min, zone).astimezone(timezone.utc)
    end = datetime.combine(fixture.target_date + timedelta(days=1), time.min, zone).astimezone(
        timezone.utc
    )
    counts = Counter()
    uid = digest(
        canonical(
            [fixture.case_id, scoped(fixture), fixture.target_date.isoformat(), group]
        ).encode()
    )
    scope_ids = frozenset((fixture.synthetic_user_id, fixture.case_id))

    def skipped(reason, bound=0):
        return Prepared(uid, group, (), None, bound, frozenset(), scope_ids, dict(counts), reason)

    def sanitized(value):
        value = clean(value).strip()
        if CREDENTIAL.search(value):
            raise Rejected("credential_like_material")
        return value

    role = fixture.character_visible_profile
    if role is None or role.knowledge != "known" or not eligible_material(role, end, fixture):
        return skipped("missing_character_profile")
    if start >= end:
        return skipped("empty_local_day")

    eligible = {}
    for row in fixture.messages:
        if scoped(row) != scoped(fixture):
            counts["other_scope"] += 1
        elif not start <= row.timestamp < end:
            counts["other_day"] += 1
        elif row.role not in CONFIRMED or CONFIRMED[row.role] != row.status:
            counts["ineligible_message"] += 1
        else:
            previous = eligible.get(row.message_id)
            if previous is not None:
                if previous != row:
                    raise Rejected("conflicting_message_duplicate")
                counts["duplicate"] += 1
            eligible[row.message_id] = row

    # A same-scope tombstone suppresses any stale delivered copy, even if deletion came later.
    removed = {
        row.message_id
        for row in fixture.messages
        if scoped(row) == scoped(fixture) and row.status in {"deleted", "revoked"}
    }
    ordered = sorted(
        (row for row in eligible.values() if row.message_id not in removed),
        key=lambda row: (row.timestamp, row.order, row.message_id),
    )
    counts["tombstoned"] = len(removed & eligible.keys())
    chat = []
    for row in ordered:
        text = sanitized(row.text)
        if text:
            entry = dict(
                source_id=row.message_id,
                # Target date is the packet day; keep exact time-of-day only
                # so large historical days fit the conservative input bound.
                time=row.timestamp.astimezone(zone).strftime("%H:%M:%S"),
                speaker=row.role,
                text=text,
            )
            if row.source_persona_version is not None:
                entry.update(
                    v=row.source_persona_version,
                    precision=row.time_precision,
                    origin=row.source_kind,
                    delivery=row.delivery_evidence,
                )
            chat.append(entry)
    counts["included_messages"] = len(chat)
    # W1 requires an exchange involving this user today. W2 owns article-only/no-chat policy.
    if not any(row["speaker"] == "user" for row in chat):
        return skipped("no_user_material")

    def material(row):
        text = sanitized(row.text)
        if not text:
            raise Rejected("blank_visible_material")
        return dict(
            source_id=row.source_id,
            observed_at=row.observed_at.astimezone(zone).isoformat(),
            knowledge=row.knowledge,
            text=text,
        )

    packet = dict(
        target_date=fixture.target_date.isoformat(),
        timezone=fixture.timezone,
        day_chat=chat,
        character_visible_profile=material(role),
    )
    if any("v" in item for item in chat):
        packet["writing_persona_version"] = fixture.persona_version
        packet["source_notes"] = (
            "v 为原素材的角色版本；质量或存档轮次不是已读/逐条投递证据，未知来源只作背景。"
        )
    evidence_ids = {row["source_id"] for row in chat} | {role.source_id}
    if len(evidence_ids) != len(chat) + 1:
        raise Rejected("ambiguous_source_id")
    for section in SECTIONS:
        rows = []
        for row in getattr(fixture, section):
            if not eligible_material(row, end, fixture):
                counts["excluded_material"] += 1
                continue
            if row.source_id in evidence_ids:
                raise Rejected("ambiguous_source_id")
            evidence_ids.add(row.source_id)
            rows.append(material(row))
        packet[section] = rows

    prior = sorted(
        (
            row
            for row in fixture.recent_articles
            if scoped(row) == scoped(fixture) and row.date < fixture.target_date
        ),
        key=lambda row: (row.date, row.article_id),
        reverse=True,
    )
    history = []
    for row in list({row.article_id: row for row in reversed(prior)}.values())[::-1][:7]:
        history.append(
            dict(
                date=row.date.isoformat(),
                title=sanitized(row.title),
                genre=sanitized(row.genre),
                opening=sanitized(row.opening),
            )
        )
    counts["history_excluded"] = len(fixture.recent_articles) - len(history)
    system = instructions(group)
    while True:
        packet["prior_fiction_non_evidence"] = history
        # Escaping angle brackets makes quoted delimiter text inert inside the JSON frame.
        data = canonical(packet).replace("<", r"\u003c").replace(">", r"\u003e")
        messages: list[ChatCompletionMessageParam] = [
            {"role": "system", "content": system},
            {"role": "user", "content": "<w1-material>\n" + data + "\n</w1-material>"},
        ]
        bound = model_input_bound(messages, {})
        if bound <= input_limit:
            return Prepared(
                uid,
                group,
                tuple(messages),
                digest(canonical(messages).encode()),
                bound,
                frozenset(evidence_ids),
                scope_ids,
                dict(counts),
            )
        if not history:
            if compact:
                original = len(chat)
                proposed = compact_chat(
                    chat, len(canonical(chat).encode()) - (bound - input_limit) - 16
                )
                if proposed and len(proposed) < original:
                    kept = {item["source_id"] for item in proposed}
                    evidence_ids.difference_update(
                        item["source_id"] for item in chat if item["source_id"] not in kept
                    )
                    counts["omitted_due_to_budget"] += original - len(proposed)
                    counts["included_messages"] = len(proposed)
                    packet["day_chat"] = chat = proposed
                    continue
            counts["omitted_due_to_budget"] = len(chat)
            return skipped("context_over_budget", bound)
        history.pop()
        counts["history_excluded"] += 1
