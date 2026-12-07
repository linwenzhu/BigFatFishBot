"""Durable writing admission across the control and channel databases."""

from dataclasses import dataclass
from datetime import datetime, timedelta
from uuid import uuid4

from ..budget import BUSINESS_TZ
from .contracts import Rejected
from .skill import digest
from .storage import ROLE, guard, mark_once, row


@dataclass(frozen=True)
class Quote:
    purpose: str
    profile: object
    input_bound: int

    @property
    def native(self):
        return self.profile.rates.cost(self.input_bound, self.profile.output)

    @property
    def system(self):
        return self.profile.system_cost(self.native)

    @property
    def tokens(self):
        return self.input_bound + self.profile.output

    def public(self):
        return dict(
            purpose=self.purpose,
            profile=self.profile.name,
            model=self.profile.model_id,
            currency=self.profile.currency,
            input_bound=self.input_bound,
            output_bound=self.profile.output,
            native=self.native,
            usd=self.system,
        )


@dataclass(frozen=True)
class Stage:
    id: str
    quote: Quote


class StageLedger:
    def __init__(self, runtime):
        self.runtime = runtime
        self.central = runtime.control.store

    def day(self, now):
        return datetime.fromtimestamp(now, BUSINESS_TZ).date()

    async def totals(self, db, scope, currency, day):
        return await row(
            db,
            """SELECT coalesce(sum(CASE WHEN currency=? THEN coalesce(actual,reserved) END),0),
               coalesce(sum(CASE WHEN currency=? AND scope_key=? THEN coalesce(actual,reserved) END),0),
               count(*),coalesce(max(blocked OR actual>reserved),0)
               FROM dw_usage WHERE day=? AND stage<>'released'""",
            (currency, currency, digest(("daily-writer:" + scope).encode()), str(day)),
        )

    @staticmethod
    def limits(config, totals):
        total, user, requests, blocked = totals
        return (
            max(0, config.daily_requests - requests),
            max(0, min(config.daily_budget - total, config.per_user - user)),
            blocked,
        )

    async def available(self, scope, config):
        async with self.central.lock:
            totals = await self.totals(
                self.central.db, scope, config.currency, self.day(self.runtime.clock())
            )
        requests, amount, blocked = self.limits(config, totals)
        return dict(requests=requests, native=amount, blocked=bool(blocked))

    async def system_available(self, channel, scope, quotes):
        budget = channel.bot.budget.global_budget
        settings = channel.bot.settings
        store = channel.bot.store
        day = str(self.day(self.runtime.clock()))
        demand = (len(quotes), sum(q.tokens for q in quotes), sum(q.system for q in quotes))
        channel_limits = (
            settings.global_daily_requests,
            settings.global_daily_tokens,
            settings.global_daily_cost_micros,
        )
        if not channel_limits[2] or (budget and not budget.limits[2]):
            return False

        def fits(used, limits):
            return all(
                not limit or old + extra <= limit
                for old, extra, limit in zip(used, demand, limits, strict=True)
            )

        rows = await store._rows(
            "SELECT requests,tokens,cost FROM model_daily WHERE day=? AND scope=?",
            (day, f"user:{scope}"),
        )
        if not fits(
            rows[0] if rows else (0, 0, 0),
            (settings.user_daily_requests, settings.user_daily_tokens, 0),
        ) or not fits(await store.model_budget_totals(day), channel_limits):
            return False
        if not budget:
            return True
        used = [await item.model_budget_totals(day) for item in budget.stores]
        return fits(tuple(map(sum, zip(*used, strict=True))), budget.limits)

    async def article_spend(self, channel, key):
        return (
            await channel.bot.store._rows(
                """SELECT coalesce(sum(native_actual),0) FROM dw_stage_attempts
               WHERE job=? AND purpose='extract' AND stage='settled'""",
                (key,),
            )
        )[0][0]

    @staticmethod
    def accepts(quotes, config, requests, native, blocked, now):
        amount = sum(quote.native for quote in quotes)
        return (
            not blocked
            and len(quotes) <= requests
            and 0 < amount <= min(native, config.per_article)
            and all(
                quote.profile.currency == config.currency
                and quote.profile.valid_fx(now)
                and quote.native
                and quote.system
                for quote in quotes
            )
        )

    async def reserve(self, channel, key, window, config, quotes):
        store = channel.bot.store
        settings = channel.bot.settings
        shared = channel.bot.budget.global_budget
        if not settings.global_daily_cost_micros or (shared and not shared.limits[2]):
            raise Rejected("system_budget_unavailable")
        now = self.runtime.clock()
        day = self.day(now)
        if (await self.article_spend(channel, key)) + sum(
            quote.native for quote in quotes
        ) > config.per_article:
            raise Rejected("budget_denied")
        stages = tuple(Stage(uuid4().hex, quote) for quote in quotes)
        async with self.central.transaction():
            requests, native, blocked = self.limits(
                config, await self.totals(self.central.db, window.scope, config.currency, day)
            )
            if not self.accepts(quotes, config, requests, native, blocked, now):
                raise Rejected("budget_denied")
            await self.central.db.executemany(
                """INSERT INTO dw_usage(attempt,day,scope_key,reserved,blocked,currency,system_reserved,
                    fx_ppm,fx_basis,fx_until,created,stage,purpose)
                    VALUES(?,?,?,?,0,?,?,?,?,?,?,'reserved',?)""",
                [
                    (
                        item.id,
                        str(day),
                        digest(("daily-writer:" + window.scope).encode()),
                        item.quote.native,
                        config.currency,
                        item.quote.system,
                        item.quote.profile.fx_ppm,
                        item.quote.profile.fx_basis,
                        item.quote.profile.fx_until,
                        now,
                        item.quote.purpose,
                    )
                    for item in stages
                ],
            )

        async def local(db):
            if not await guard(db, window.scope, window.generation, window.consent):
                raise Rejected("authorization_changed")
            if not await row(
                db,
                "SELECT 1 FROM dw_jobs WHERE id=? AND scope=? AND status='pending'",
                (key, window.scope),
            ):
                raise Rejected("job_unavailable")
            if await row(
                db,
                """SELECT 1 FROM dw_stage_attempts WHERE job=? AND stage IN ('reserved','egress_started','unknown')
                       UNION SELECT 1 FROM dw_stage_attempts WHERE job=? AND purpose='author' AND stage='settled'""",
                (key, key),
            ):
                raise Rejected("stage_already_attempted")
            if any(item.quote.purpose == "extract" for item in stages) and await row(
                db,
                "SELECT 1 FROM dw_stage_attempts WHERE job=? AND purpose='extract' AND stage='settled'",
                (key,),
            ):
                raise Rejected("extraction_already_attempted")
            await db.executemany(
                """INSERT INTO dw_stage_attempts(attempt,job,channel,user_scope,day,purpose,stage,tokens,
                   system_reserved,native_reserved,model,profile_key,currency,fx,created)
                   VALUES(?,?,?,?,?,?,'reserved',?,?,?,?,?,?,?,?)""",
                [
                    (
                        item.id,
                        key,
                        window.channel,
                        window.scope,
                        str(day),
                        item.quote.purpose,
                        item.quote.tokens,
                        item.quote.system,
                        item.quote.native,
                        item.quote.profile.model_id,
                        item.quote.profile.key,
                        config.currency,
                        item.quote.profile.fx_ppm,
                        now,
                    )
                    for item in stages
                ],
            )

        arguments = (
            str(day),
            window.scope,
            [
                (
                    item.quote.tokens,
                    item.quote.system,
                    (
                        item.id,
                        ROLE,
                        "daily-writing-" + item.quote.purpose,
                        item.quote.profile.model_id,
                        item.quote.profile.name,
                    ),
                )
                for item in stages
            ],
            (
                settings.global_daily_requests,
                settings.global_daily_tokens,
                settings.global_daily_cost_micros,
            ),
            (settings.user_daily_requests, settings.user_daily_tokens),
            str(day - timedelta(days=14)),
        )
        accepted = False
        try:
            accepted = (
                await shared.reserve_batch(store, *arguments, on_reserved=local)
                if shared
                else await store.reserve_model_batch(*arguments, on_reserved=local)
            )
            if not accepted:
                raise Rejected("budget_denied")
            return stages
        finally:
            if not accepted:
                for item in stages:
                    await self.resolve(store, item.id, recover=True)

    async def egress(self, store, key, window, stage, approved):
        now = self.runtime.clock()
        async with store.transaction():
            db = store.db
            if not await row(db, "SELECT 1 FROM dw_jobs WHERE id=? AND status='pending'", (key,)):
                return False
            if not await guard(
                db, window.scope, window.generation, window.consent
            ) or not await approved(db):
                return False
            current = await row(
                db, "SELECT day,stage FROM dw_stage_attempts WHERE attempt=?", (stage.id,)
            )
            if not current or current != (str(self.day(now)), "reserved"):
                return False
            if stage.quote.purpose == "author":
                full = await row(db, "SELECT start,end FROM dw_jobs WHERE id=?", (key,))
                if not await mark_once(db, window.scope, window.day, *full, now):
                    raise Rejected("daily_attempt_already_used")
                await db.execute(
                    """UPDATE dw_jobs SET status='generating',attempt=?,profile=?,currency=?,reserved=?,updated=?
                       WHERE id=? AND status='pending'""",
                    (
                        stage.id,
                        stage.quote.profile.name,
                        stage.quote.profile.currency,
                        stage.quote.native,
                        now,
                        key,
                    ),
                )
            await db.execute(
                "UPDATE dw_stage_attempts SET stage='egress_started' WHERE attempt=?", (stage.id,)
            )
        # Local egress state is authoritative after a crash. Until central is updated, the reserved
        # row already consumes the same quota.
        await self.central._write(
            "UPDATE dw_usage SET stage='egress_started',blocked=1 WHERE attempt=? AND stage='reserved'",
            (stage.id,),
        )
        return True

    async def settle(self, store, window, stage, response):
        profile = stage.quote.profile
        prompt, output = response.prompt_tokens, response.completion_tokens
        cache, write, reasoning = (
            response.cached_input_tokens,
            response.cache_write_tokens,
            response.reasoning_tokens,
        )
        if (
            type(prompt) is not int
            or type(output) is not int
            or min(prompt, output) <= 0
            or any(
                v is not None and (type(v) is not int or v < 0) for v in (cache, write, reasoning)
            )
            or (cache or 0) + (write or 0) > prompt
            or (reasoning or 0) > output
        ):
            raise Rejected("missing_or_invalid_usage")
        actual = profile.rates.cost(prompt, output, cached=cache, write=write)
        system = profile.system_cost(actual)
        valid_model = response.model_version == profile.model_id
        overrun = (
            actual > stage.quote.native
            or prompt > stage.quote.input_bound
            or output > profile.output
        )
        reason = (
            "unexpected_model_identity"
            if not valid_model
            else "usage_exceeds_reservation"
            if overrun
            else None
        )
        async with store.transaction():
            db = store.db
            found = await row(
                db, "SELECT day,stage FROM dw_stage_attempts WHERE attempt=?", (stage.id,)
            )
            if not found or found[1] != "egress_started":
                raise Rejected("stage_already_attempted")
            await store._settle_model(
                found[0],
                window.scope,
                prompt + output - stage.quote.tokens,
                system - stage.quote.system,
                meter=(
                    stage.id,
                    prompt,
                    output,
                    system,
                    profile.model_id if valid_model else None,
                    cache,
                    write,
                    reasoning,
                ),
            )
            await db.execute(
                """UPDATE dw_stage_attempts SET stage='settled',native_actual=?,system_actual=?,reason=?
                   WHERE attempt=?""",
                (actual, system, reason, stage.id),
            )
            if stage.quote.purpose == "author":
                await db.execute(
                    """UPDATE dw_jobs SET actual=?,input_tokens=?,output_tokens=?,actual_model=?
                       WHERE attempt=? AND status='generating'""",
                    (actual, prompt, output, profile.model_id if valid_model else None, stage.id),
                )
        await self.resolve(store, stage.id, recover=False)
        if reason:
            raise Rejected(reason)
        if (
            response.finish_reason not in (None, "stop")
            or response.tool_calls
            or response.provider_web_steps
        ):
            raise Rejected("unexpected_completion")

    async def resolve(self, store, identifier, *, recover):
        async with store.transaction():
            db = store.db
            found = await row(
                db,
                """SELECT stage,day,user_scope,tokens,system_reserved,native_actual,system_actual,reason,job,purpose
                       FROM dw_stage_attempts WHERE attempt=?""",
                (identifier,),
            )
            if found:
                stage, day, scope, tokens, reserve, actual, system, reason, key, purpose = found
                if stage == "reserved" and recover:
                    await db.execute(
                        """UPDATE model_daily SET requests=max(0,requests-1),tokens=max(0,tokens-?),cost=max(0,cost-?)
                           WHERE day=? AND scope IN ('global',?)""",
                        (tokens, reserve, day, f"user:{scope}"),
                    )
                    await db.execute(
                        """UPDATE d13_model_meter SET input=0,output=0,estimated=0 WHERE id=?""",
                        (identifier,),
                    )
                    stage = "released"
                    await db.execute(
                        "UPDATE dw_stage_attempts SET stage='released' WHERE attempt=?",
                        (identifier,),
                    )
                elif stage == "egress_started" and recover:
                    stage = "unknown"
                    await db.execute(
                        "UPDATE dw_stage_attempts SET stage='unknown',reason='outcome_unknown' WHERE attempt=?",
                        (identifier,),
                    )
                    await db.execute(
                        """UPDATE dw_jobs SET status='unknown',reason='outcome_unknown'
                           WHERE id=? AND status IN ('pending','generating','failed','paused')""",
                        (key,),
                    )
            elif recover:
                stage, actual, system, reason = None, None, None, None
            else:
                return
        if stage is None:
            # A missing local hold is releasable only before central records egress.
            existing = await self.central._rows(
                "SELECT stage FROM dw_usage WHERE attempt=?", (identifier,)
            )
            if not existing:
                return
            stage = "unknown" if existing[0][0] == "egress_started" else "released"
        if stage in {"released", "settled", "unknown"}:
            await self.central._write(
                """UPDATE dw_usage SET stage=?, actual=?,system_actual=?,blocked=?
                   WHERE attempt=? AND stage IN ('reserved','egress_started')""",
                (
                    stage,
                    0 if stage == "released" else actual,
                    0 if stage == "released" else system,
                    int(stage == "unknown" or bool(reason)),
                    identifier,
                ),
            )

    async def recover(self):
        attempts = await self.central._rows(
            """SELECT attempt FROM dw_usage WHERE stage IN ('reserved','egress_started') AND created<?""",
            (self.runtime.clock() - 180,),
        )
        for (identifier,) in attempts:
            store = self.central
            for channel in self.runtime.channels.values():
                if await channel.bot.store._rows(
                    "SELECT 1 FROM dw_stage_attempts WHERE attempt=?", (identifier,)
                ):
                    store = channel.bot.store
                    break
            await self.resolve(store, identifier, recover=True)
