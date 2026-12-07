"""Build a historical, scope-bound packet from the channel's authoritative store."""

from datetime import date, datetime, timezone

from ..persona.lorebook import lorebook
from ..persona.memory import recall_terms
from ..persona.plot import revision
from .context import prepare
from .contracts import INTERNAL_MARKERS, Material, Message, PastArticle, Rejected, WritingInput
from .skill import WRITING_VERSION, digest
from .sources import Window, chat_sources
from .storage import ROLE


async def prepare_day(
    bot,
    role,
    job,
    config,
    *,
    skill_version=WRITING_VERSION,
    narration=None,
    window: Window | None = None,
    chat=None,
    evidence=None,
):
    scope, day, zone, start, end, generation, consent, version, subscribed, model_since = job
    if role.version != version or version > 1000:
        raise Rejected("role_version_changed")
    vault = bot.plot.load(role)
    base = dict(
        channel=config[0], synthetic_user_id="syn-current", persona_id=ROLE, persona_version=version
    )
    store = bot.store

    def safe(text):
        if any(marker in text for marker in INTERNAL_MARKERS):
            raise Rejected("internal_marker_material")
        if vault:
            text = vault.redact(text)
            if vault.protects(text):
                raise Rejected("hidden_material")
        return text

    def observed(stamp):
        return datetime.fromtimestamp(stamp, timezone.utc)

    def material(source, stamp, text, knowledge="known"):
        return Material(
            **base,
            source_id=source,
            observed_at=observed(stamp),
            knowledge=knowledge,
            visibility="vera",
            text=safe(text),
        )

    after = max(start, subscribed, model_since)
    if evidence is not None:
        rows = ()
    elif window is not None:
        if chat is None:
            chat = await chat_sources(store, window, config[2])
        rows = tuple(item[:5] for item in chat)
    else:
        profile_rows = await store._rows(
            "SELECT profile_key FROM dw_subscriptions WHERE scope=?", (scope,)
        )
        profile_key = profile_rows[0][0] if profile_rows else ""
        rows = await store._rows(
            """SELECT m.source,m.stamp,m.side,m.body,m.version FROM dw_material m
               WHERE m.scope=? AND m.generation=? AND m.consent=? AND m.stamp<? AND m.expires>?
                 AND (m.stamp>=? OR (m.stamp>=? AND m.history=1 AND EXISTS(
                     SELECT 1 FROM dw_history h WHERE h.scope=m.scope AND h.consent=m.consent
                       AND h.generation=m.generation AND h.profile_key=? AND m.stamp>=h.start AND m.stamp<h.end)))
               ORDER BY m.stamp, m.rowid LIMIT 1001""",
            (scope, generation, consent, end, config[2], after, start, profile_key),
        )
    if len(rows) > 1000 or any(len(body) > 12000 for _, _, _, body, _ in rows):
        raise Rejected("context_over_budget")
    if any(
        not isinstance(captured_version, int) or captured_version <= 0 or captured_version > version
        for _, _, _, _, captured_version in rows
    ):
        raise Rejected("role_version_unknown")
    messages = [
        Message(
            **base,
            message_id=f"chat-{index}",
            timestamp=observed(stamp),
            order=index,
            role=side,
            status="received" if side == "user" else "delivered",
            text=safe(body),
        )
        for index, (_, stamp, side, body, _) in enumerate(rows)
    ]
    recent = (
        ()
        if evidence is not None
        else await store._rows(
            """SELECT j.day,a.title,a.genre,substr(a.body,1,300)
           FROM dw_articles a JOIN dw_jobs j ON j.id=a.id WHERE j.scope=? AND j.generation=?
           AND j.consent=? AND j.version=? AND j.end<=? AND a.expires>?
           ORDER BY j.end DESC LIMIT ?""",
            (scope, generation, consent, version, start, config[2], config[1].history),
        )
    )
    # Derived or mutable memory and undated state are excluded. Immutable explicit memory
    # since both grants is eligible only if it has never been superseded.
    memories = (
        ()
        if evidence is not None
        else await store._rows(
            """SELECT created,content FROM memory_items WHERE user_id=? AND persona_id=?
           AND persona_version=? AND pinned=1 AND kind='fact'
           AND provenance='user_stated' AND created>=? AND created<?
           ORDER BY created DESC,id DESC LIMIT 12""",
            (scope, ROLE, version, max(subscribed, model_since), end),
        )
    )
    plot = []
    if vault:
        plot_rows = await store._rows(
            """SELECT clue_id,revision,created,1 FROM plot_evidence WHERE user_id=? AND persona_id=?
               AND created>=? AND created<? UNION ALL
               SELECT p.clue_id,p.revision,e.created,0 FROM plot_chat_evidence p
               JOIN conversation_events e ON e.id=p.event_id
               WHERE e.user_id=? AND e.persona_id=? AND e.created>=? AND e.created<?
               ORDER BY 3 LIMIT 60""",
            (scope, ROLE, after, end, scope, ROLE, after, end),
        )
        seen = set()
        for key, recorded, stamp, manual in plot_rows:
            if key not in vault.clues or key in seen:
                continue
            clue = vault.clues[key]
            expected = revision(clue) if manual else vault.evidence_revision(key)
            if recorded == expected and not vault.protects(clue.text):
                plot.append(material(f"plot-{len(plot)}", stamp, clue.text))
                seen.add(key)
    # No author-only vault secrets, current relationship state, or untimestamped plot state.
    # Relationship evidence comes directly from the authorized conversation.
    terms = recall_terms(" ".join(item.text for item in messages))
    ranked = [
        (len(terms & recall_terms(field.label + " " + field.text)), field)
        for field in lorebook(role)
        if field.field_id not in {"core", "voice"} and field.text.strip()
    ]
    ranked.sort(key=lambda pair: (-pair[0], pair[1].field_id))
    lore = [
        material(f"lore-{index}", start, field.text)
        for index, (score, field) in enumerate(ranked[:3])
        if score and not (vault and vault.protects(field.text))
    ]
    prepared = prepare(
        WritingInput(
            **base,
            case_id="syn-daily",
            target_date=date.fromisoformat(day),
            timezone=zone,
            messages=messages,
            character_visible_profile=material(
                "vera-profile",
                start,
                "\n".join(
                    filter(
                        None,
                        (
                            role.name,
                            role.description,
                            role.core,
                            role.voice,
                        ),
                    )
                ),
            ),
            visible_lore=lore,
            visible_memories=tuple(
                material(f"memory-{index}", stamp, content)
                for index, (stamp, content) in enumerate(memories)
            ),
            known_plot_state=plot,
            recent_articles=tuple(
                PastArticle(
                    **base,
                    article_id=f"past-{i}",
                    date=stamp,
                    title=safe(title),
                    genre=safe(genre),
                    opening=safe(opening),
                )
                for i, (stamp, title, genre, opening) in enumerate(recent)
            ),
        ),
        "D",
        skill_version=skill_version,
        narration=narration,
        evidence=evidence,
    )
    return prepared, vault


def bundle_hash(prepared):
    return digest(prepared.messages[0]["content"].encode())
