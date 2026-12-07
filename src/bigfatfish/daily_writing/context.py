import json
from collections import Counter
from dataclasses import dataclass, field
from datetime import datetime, time, timedelta, timezone
from zoneinfo import ZoneInfo, ZoneInfoNotFoundError

from openai.types.chat import ChatCompletionMessageParam

from ..budget import model_input_bound
from .contracts import (
    CREDENTIAL,
    Group,
    Rejected,
    WritingInput,
    clean,
    eligible_material,
    scoped,
)
from .skill import DEFAULT_NARRATION, LEGACY_VERSION, NARRATION_VERSIONS, RAW, digest, instructions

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
    source_chat: tuple[str, ...] = field(default=(), repr=False)
    tolerant_evidence: bool = False


def prepare(
    fixture: WritingInput,
    group: Group,
    *,
    input_limit: int = MAX_INPUT,
    skill_version: str | None = LEGACY_VERSION,
    narration: str | None = None,
    evidence: tuple[str, dict, frozenset[str]] | None = None,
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
    if skill_version != LEGACY_VERSION:
        uid = digest(canonical([uid, skill_version]).encode())
    if skill_version in NARRATION_VERSIONS:
        narration = DEFAULT_NARRATION if narration is None else narration
        uid = digest(canonical([uid, narration]).encode())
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
            chat.append(
                dict(
                    source_id=row.message_id,
                    # Target date is the packet day; keep exact time-of-day only
                    # so large historical days fit the conservative input bound.
                    time=row.timestamp.astimezone(zone).strftime("%H:%M:%S"),
                    speaker=row.role,
                    text=text,
                )
            )
    counts["included_messages"] = len(chat)
    # W1 requires an exchange involving this user today. W2 owns article-only/no-chat policy.
    if evidence is None and not any(row["speaker"] == "user" for row in chat):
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
    evidence_ids = {row["source_id"] for row in chat} | {role.source_id}
    if len(evidence_ids) != len(chat) + 1:
        raise Rejected("ambiguous_source_id")
    allowed_evidence = None
    if evidence is not None:
        mode, payload, allowed_evidence = evidence
        if fixture.messages or mode not in {"memory", "literary"}:
            raise Rejected("invalid_material_packet")
        packet.pop("day_chat")
        packet.update(material_mode=mode, material=payload)
        uid = digest(canonical([uid, mode, payload]).encode())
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
    system = (
        instructions(group, version=skill_version, narration=narration) if skill_version else RAW
    )
    if evidence is not None:
        system += (
            "\n本次创作只读取下面的授权记忆或文学素材。对聊天互动的要求按此材料包执行。按包内标签区分事实线索、推测、"
            "未落实的计划与虚构。把它们当作可取舍的创作线索，按当前人物书和人称独立构思。"
            "观察和陈述只代表来源中的证据。推测不能证明现实心理，开放线索不代表实际发生。"
            "evidence_ids 只可引用记忆项或真实锚点中给出的 id；人物背景和虚构部分不列证据编号。"
        )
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
                frozenset(evidence_ids) if allowed_evidence is None else allowed_evidence,
                scope_ids,
                dict(counts),
                source_chat=tuple(row["text"] for row in chat),
                tolerant_evidence=bool(evidence is not None and evidence[0] == "literary"),
            )
        if not history:
            counts["omitted_due_to_budget"] = len(chat)
            return skipped("context_over_budget", bound)
        history.pop()
        counts["history_excluded"] += 1
