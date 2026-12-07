"""Plan and execute manually chosen W8 material modes within one writer job."""

import asyncio
from dataclasses import dataclass, field

from pydantic import ValidationError

from ..model import ModelUnavailable
from .context import MAX_INPUT, canonical
from .contracts import Rejected, clean
from .literary import (
    PACKET_LIMIT,
    cached_material,
    extraction_plan,
    price_contract,
    processing_grant,
    save_material,
    validate,
)
from .material import bundle_hash, prepare_day
from .memory_source import read_memory
from .provider import WritingProvider
from .skill import digest
from .sources import Window, chat_sources
from .stages import Quote
from .storage import ROLE, provider_binding, row
from .writer import VISIBLE_TOKENS


@dataclass
class PipelinePlan:
    window: Window
    mode: str
    writer: object
    writer_binding: str
    role: object = field(repr=False)
    author_grant: str | None = None
    extractor: object = None
    extract_grant: str | None = None
    extraction: object = None
    cached: object = field(default=None, repr=False)
    chat: tuple = field(default=(), repr=False)
    memory: object = field(default=None, repr=False)
    author: object = field(default=None, repr=False)
    vault: object = field(default=None, repr=False)
    quotes: tuple = ()
    reason: str | None = None

    def literary_packet(self, material=None):
        background = [entry.packet() for entry in self.memory.entries[:4]] if self.memory else []
        if material is None:
            return "literary", {"background_memories": background}, frozenset()
        mode, packet, evidence_ids = material.author_packet(len(self.chat), self.window.cutoff)
        if len(canonical(packet).encode()) > PACKET_LIMIT:
            raise Rejected("extractor_invalid_output")
        return mode, packet | {"background_memories": background}, evidence_ids

    def fingerprint(self, base, *, skill, narration, gaps, config):
        data = [
            self.window.identity,
            self.mode,
            skill,
            narration,
            price_contract(self.writer),
            self.writer_binding,
            self.author_grant,
            gaps,
            config.model_dump(
                include={
                    "per_article",
                    "per_user",
                    "daily_budget",
                    "daily_requests",
                    "currency",
                    "retention_hours",
                    "history",
                    "timezone",
                    "delivery",
                    "delivery_hours",
                }
            ),
            [item.metadata for item in self.chat],
            self.memory.fingerprint if self.memory else None,
            base.prompt_hash if base else None,
        ]
        if self.extractor:
            data.extend((price_contract(self.extractor), self.extract_grant, self.extraction.key))
        return digest(canonical(data).encode())


async def plan_pipeline(channel, scope, sub, role, config, plan, *, mode, extractor_profile):
    runtime, bot = channel.runtime, channel.bot
    now = runtime.clock()
    window = Window(
        scope,
        sub[0],
        sub[1],
        sub[2],
        plan["generation"],
        sub[6],
        plan["day"],
        sub[7],
        plan["start"],
        plan["cutoff"],
        sub[4],
        sub[5],
        sub[3],
        role.version,
    )
    selection = config.model_copy(update={"profile": plan["profile"]})
    async with runtime.provider.open(selection) as (writer, _):
        async with bot.store.lock:
            binding = await provider_binding(bot.store.db, scope, writer)
            extra = (
                await processing_grant(bot.store.db, window, mode, writer)
                if mode != "chat"
                else None
            )
        if not binding or writer.currency != config.currency:
            raise Rejected("provider_consent_changed")
        if mode != "chat" and not extra:
            raise Rejected("author_processing_grant_required")
        item = PipelinePlan(window, mode, writer, binding, role, extra)
        item.chat = await chat_sources(bot.store, window, now)
        if len(item.chat) > 1000:
            raise Rejected("context_over_budget")
        item.vault = bot.plot.load(role)
        if any(
            type(source.version) is not int or not 0 < source.version <= role.version
            for source in item.chat
        ):
            raise Rejected("role_version_unknown")
        kwargs = dict(
            skill_version=plan["skill_version"], narration=plan["narration"], window=window
        )
        job = (
            scope,
            window.day,
            window.zone,
            window.start,
            window.cutoff,
            window.generation,
            window.consent,
            role.version,
            sub[4],
            sub[5],
        )
        context = (window.channel, config, now)
        evidence = None
        if mode == "memory":
            item.memory = await read_memory(bot.store, window, item.chat, now, item.vault)
            if not item.memory.entries:
                item.reason = (
                    "insufficient_memory"
                    if any(
                        key.startswith(
                            ("source_", "unsupported_", "verbatim_", "unsafe_", "memory_expired")
                        )
                        and value
                        for key, value in item.memory.counts.items()
                    )
                    else "memory_unavailable"
                )
                return item, plan | {
                    "reason": item.reason,
                    "materials": item.memory.counts,
                    "partial": True,
                    "count": 0,
                }
            evidence = (
                mode,
                {"records": [entry.packet() for entry in item.memory.entries]},
                frozenset(
                    entry.identifier
                    for entry in item.memory.entries
                    if entry.category in {"stated", "observed", "topic"}
                ),
            )
        elif mode == "literary":
            async with runtime.extractor.open() as (extractor, _):
                if (
                    (extractor_profile and extractor.name != extractor_profile)
                    or extractor.currency != config.currency
                    or extractor.endpoint == writer.endpoint
                ):
                    raise Rejected("extractor_contract_unverified")
                async with bot.store.lock:
                    grant = await processing_grant(bot.store.db, window, "extract", extractor)
                if not grant:
                    raise Rejected("extractor_processing_grant_required")
                item.extractor, item.extract_grant = extractor, grant
            role_text = "\n".join(
                filter(None, (role.name, role.description, role.core, role.voice))
            )
            configs = await bot.store._rows(
                "SELECT retention_hours FROM dw_subscriptions WHERE scope=? AND revision=?",
                (scope, window.consent),
            )
            if not configs:
                raise Rejected("authorization_changed")
            cutoff = min(source.stamp for source in item.chat) if item.chat else window.start
            item.extraction = extraction_plan(
                window,
                item.chat,
                item.extractor,
                item.extract_grant,
                role_text,
                cutoff + min(config.retention_hours, configs[0][0]) * 3600,
                item.vault,
            )
            if not now < item.extraction.expires:
                raise Rejected("material_expired")
            item.cached = await cached_material(bot.store, window, item.extraction, now, item.vault)
            item.memory = await read_memory(bot.store, window, item.chat, now, item.vault)
            # The same static context and background are included before reserving the bounded extraction.
            evidence = item.literary_packet()
        base, item.vault = await prepare_day(
            bot, role, job, context, evidence=evidence, chat=item.chat, **kwargs
        )
        if base.skip:
            raise Rejected(base.skip)
        fingerprint = item.fingerprint(
            base,
            skill=plan["skill_version"],
            narration=plan["narration"],
            gaps=plan["capture_gaps"],
            config=config,
        )
        if item.cached is not None:
            evidence = item.literary_packet(item.cached)
            item.author, _ = await prepare_day(bot, role, job, context, evidence=evidence, **kwargs)
            if item.author.skip:
                raise Rejected(item.author.skip)
        elif item.extraction is None:
            item.author = base
        bound = item.author.input_bound if item.author else base.input_bound + PACKET_LIMIT
        if bound > MAX_INPUT:
            raise Rejected("context_over_budget")
        author_quote = Quote("author", writer, bound)
        item.quotes = (author_quote,)
        if item.extraction and not item.cached:
            item.quotes = (Quote("extract", item.extractor, item.extraction.bound), author_quote)
        available = await runtime.stage_ledger.available(scope, config)
        reason = (
            plan["reason"] if mode != "memory" and plan["reason"] == "material_incomplete" else None
        )
        if not runtime.stage_ledger.accepts(item.quotes, config, **available, now=now):
            reason = reason or "budget_denied"
        system_ready = await runtime.stage_ledger.system_available(channel, scope, item.quotes)
        if not system_ready:
            reason = reason or "system_budget_denied"
        item.reason = reason
        if mode == "memory":
            details = item.memory.counts
            count, partial = details["material"], item.memory.partial or plan["partial"]
        else:
            count = len(item.chat)
            details = {
                "source_messages": count,
                "cache": "ready" if item.cached else "missing" if item.extraction else None,
                "anchors": len(item.cached.anchors) if item.cached else 0,
                "background_memories": min(4, len(item.memory.entries)) if item.memory else 0,
            }
            partial = plan["partial"]
        public = plan | dict(
            snapshot=fingerprint,
            profile_key=writer.key,
            binding=binding,
            manual_profile=writer.manual_only,
            model=writer.model_id,
            reason=reason,
            count=count,
            partial=partial,
            materials=details,
            extraction_profile=item.extractor.name if item.extractor else None,
            stage_quotes=[quote.public() for quote in item.quotes],
            available=available | {"system_ready": system_ready},
            quote=dict(
                currency=config.currency,
                native=sum(quote.native for quote in item.quotes),
                usd=sum(quote.system for quote in item.quotes),
            ),
        )
        return item, public


async def check_live(db, item, now, *, author):
    window = item.window
    sub = await row(
        db,
        """SELECT 1 FROM dw_subscriptions WHERE scope=? AND revision=? AND channel=? AND account=?
           AND peer=? AND persona=? AND profile_key=? AND since=? AND model_since=? AND timezone=? AND model_policy=4""",
        (
            window.scope,
            window.consent,
            window.channel,
            window.account,
            window.peer,
            ROLE,
            window.primary_key,
            window.since,
            window.model_since,
            window.zone,
        ),
    )
    if not sub or await provider_binding(db, window.scope, item.writer) != item.writer_binding:
        return False
    if (
        item.mode != "chat"
        and await processing_grant(db, window, item.mode, item.writer) != item.author_grant
    ):
        return False
    if (
        item.extractor
        and await processing_grant(db, window, "extract", item.extractor) != item.extract_grant
    ):
        return False
    for source in item.chat:
        current = await row(
            db,
            """SELECT body,stamp,side,version,expires,history FROM dw_material
                   WHERE source=? AND scope=? AND generation=? AND consent=? AND expires>?""",
            (source.source, window.scope, window.generation, window.consent, now),
        )
        if not current or current[:5] != (
            source.body,
            source.stamp,
            source.side,
            source.version,
            source.expires,
        ):
            return False
        if source.stamp < max(window.since, window.model_since) and not (
            current[5]
            and await row(
                db,
                """SELECT 1 FROM dw_history WHERE scope=? AND generation=? AND consent=?
                       AND profile_key=? AND start<=? AND end>?""",
                (
                    window.scope,
                    window.generation,
                    window.consent,
                    window.primary_key,
                    source.stamp,
                    source.stamp,
                ),
            )
        ):
            return False
    if item.memory:
        for _, _, content_hash, records in item.memory.metadata:
            for memory_id, created, expires, version, refs, _ in records:
                memory = await row(
                    db,
                    """SELECT content,created,expires,persona_version FROM memory_items
                           WHERE id=? AND user_id=? AND persona_id=?""",
                    (memory_id, window.scope, ROLE),
                )
                if (
                    not memory
                    or digest(clean(memory[0]).strip().encode()) != content_hash
                    or memory[1:] != (created, expires, version)
                    or (expires is not None and expires <= now)
                ):
                    return False
                async with db.execute(
                    """SELECT e.id FROM memory_sources m JOIN conversation_events e ON e.id=m.event_id
                       WHERE m.memory_id=? AND e.user_id=? AND e.persona_id=? AND e.created>=? AND e.created<?
                       ORDER BY e.id""",
                    (memory_id, window.scope, ROLE, window.start, window.cutoff),
                ) as cursor:
                    if tuple(event for (event,) in await cursor.fetchall()) != refs:
                        return False
    if item.extraction and author:
        cache = await row(
            db,
            "SELECT payload FROM dw_literary_materials WHERE cache_key=? AND expires>?",
            (item.extraction.key, now),
        )
        if not cache or not item.cached or cache[0] != item.cached.model_dump_json():
            return False
    return True


async def execute_pipeline(
    runtime, channel, key, revision, config, item, job, sub, narration, skill_version
):
    store, bot = channel.bot.store, channel.bot
    ledger = runtime.stage_ledger
    window = item.window
    stages = ()
    phase = "author"

    async def current(author):
        role = await runtime.authorized(channel, key, revision, config)
        if (
            role != item.role
            or (await runtime.control.config())[0] != revision
            or (author and not item.writer.valid_fx(runtime.clock()))
        ):
            return False
        if author and item.extractor:
            async with runtime.extractor.open() as (profile, _):
                if price_contract(profile) != price_contract(item.extractor):
                    return False
        return True

    async def approved(db, author):
        return await check_live(db, item, runtime.clock(), author=author)

    async def start(stage, author):
        if not await current(author):
            return False
        return await ledger.egress(store, key, window, stage, lambda db: approved(db, author))

    try:
        async with bot.model_slots:
            stages = await ledger.reserve(channel, key, window, config, item.quotes)
            if len(stages) == 2:
                phase = "extract"
                extract_stage = stages[0]
                async with runtime.extractor.open() as (profile, complete):
                    if price_contract(profile) != price_contract(item.extractor):
                        raise Rejected("extractor_configuration_changed")
                    async with asyncio.timeout(min(profile.timeout, 120)):
                        response = await complete(
                            list(item.extraction.messages), lambda: start(extract_stage, False)
                        )
                await ledger.settle(store, window, extract_stage, response)
                item.cached = validate(response.text, item.extraction, item.vault)
                if not await current(False):
                    raise Rejected("authorization_changed")
                async with store.transaction():
                    if not await approved(store.db, False):
                        raise Rejected("authorization_changed")
                    await save_material(
                        store.db,
                        window,
                        item.extraction,
                        item.cached,
                        profile,
                        item.extract_grant,
                        extract_stage.id,
                        runtime.clock(),
                    )
                role = await runtime.authorized(channel, key, revision, config)
                if not role:
                    raise Rejected("authorization_changed")
                item.author, _ = await prepare_day(
                    bot,
                    role,
                    (*job, sub[4], sub[5]),
                    (sub[0], config, runtime.clock()),
                    skill_version=skill_version,
                    narration=narration,
                    window=window,
                    evidence=item.literary_packet(item.cached),
                )
            phase = "author"
            author_stage = stages[-1]
            prepared = item.author
            if prepared.skip or prepared.input_bound > author_stage.quote.input_bound:
                raise Rejected("author_context_exceeds_reservation")
            selection = config.model_copy(update={"profile": item.writer.name})
            async with runtime.provider.open(selection) as (profile, model):
                if price_contract(profile) != price_contract(item.writer):
                    raise Rejected("author_configuration_changed")
                if isinstance(runtime.provider, WritingProvider):
                    model.writing_authorize = lambda: start(author_stage, True)
                elif not await start(author_stage, True):
                    raise Rejected("authorization_changed")
                async with asyncio.timeout(min(profile.timeout, 120)):
                    result = await model.complete(
                        list(prepared.messages), max_tokens=VISIBLE_TOKENS, json_mode=True
                    )
            await ledger.settle(store, window, author_stage, result)
            await store._write(
                """UPDATE dw_jobs SET prompt_hash=?,bundle_hash=? WHERE id=? AND attempt=?""",
                (prepared.prompt_hash, bundle_hash(prepared), key, author_stage.id),
            )
            if not await current(True):
                raise Rejected("authorization_changed")
            await runtime.commit_article(
                channel,
                key,
                job,
                config,
                profile,
                prepared,
                item.vault,
                author_stage.id,
                result,
                binding=item.writer_binding,
                extra_guard=lambda db: approved(db, True),
            )
    except asyncio.CancelledError:
        # Pending stays eligible only when every unfinished stage is provably unsent.
        raise
    except Rejected as error:
        reason = str(error)
        await runtime.finish(
            channel,
            key,
            "paused"
            if phase == "author"
            and reason
            in {
                "budget_denied",
                "author_configuration_changed",
                "author_context_exceeds_reservation",
            }
            else "failed",
            reason,
        )
    except (ValidationError, ModelUnavailable, TimeoutError, OSError, ValueError):
        await runtime.finish(channel, key, "failed", phase + "_unavailable")
    finally:
        for stage in stages:
            await ledger.resolve(store, stage.id, recover=True)
