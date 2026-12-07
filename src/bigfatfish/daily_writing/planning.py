"""Deterministic day selection and consent-bound commands for Core."""

from datetime import datetime, time, timedelta
from zoneinfo import ZoneInfo

from ..budget import BUSINESS_TZ
from ..model import ModelUnavailable
from .context import MAX_INPUT, canonical
from .contracts import Rejected
from .material import bundle_hash, prepare_day
from .repository import WINDOW, read_window, window_params
from .skill import digest
from .storage import once_used, row, window

REOPENABLE = frozenset({"skipped", "cancelled", "retriable_pre_egress"})
PERMANENT_REASONS = frozenset({"daily_attempt_already_used", "user_deleted", "admin_deleted"})


async def can_reopen(db, scope, state, reason, attempt, day, start, end, now):
    if state not in REOPENABLE or reason in PERMANENT_REASONS:
        return False
    if attempt and not await row(
        db, "SELECT 1 FROM d17_model_attempts WHERE id=? AND state='released'", (attempt,)
    ):
        # A rejected system hold has no model attempt row, but a definite released
        # reservation can be recorded in the job's pre-dispatch status.
        if state != "retriable_pre_egress" or await row(
            db, "SELECT 1 FROM d17_model_attempts WHERE id=?", (attempt,)
        ):
            return False
    return not await once_used(db, scope, day, start, end, now)


def due_at(stamp, zone, at, *, following=False):
    tz = ZoneInfo(zone)
    local = datetime.fromtimestamp(stamp, tz)
    due = datetime.combine(local.date(), time.fromisoformat(at), tz)
    if following and due.timestamp() <= stamp:
        due += timedelta(days=1)
    return due.timestamp()


async def preflight(channel, scope, day, *, cutoff=None, preparing=False):
    runtime = channel.runtime
    now = runtime.clock()
    revision, config = await runtime.control.config()
    sub = await channel.subscription(scope)
    if not sub or sub[5] is None or not await channel.permitted(scope):
        raise Rejected("authorization_changed")
    zone = sub[7]
    today = datetime.fromtimestamp(now, ZoneInfo(zone)).date()
    day = day or today - timedelta(days=1)
    if day > today:
        raise Rejected("future_date")
    start, end = window(zone, day)
    if cutoff is None:
        cutoff = min(end, now)
    if not start <= cutoff <= min(end, now):
        raise Rejected("invalid_cutoff")
    store = channel.bot.store
    generation = await store.generation(scope)
    eligible_start = max(start, sub[4], sub[5])
    rows = await read_window(
        store, scope, generation, sub[6], start, cutoff, now, eligible_start, sub[3]
    )
    gaps = await store._rows(
        "SELECT stamp FROM dw_gaps WHERE scope=? AND stamp>=? AND stamp<? ORDER BY stamp",
        (scope, eligible_start, cutoff),
    )
    matches = await store._rows(
        """SELECT j.id,j.status,j.cutoff,a.id IS NOT NULL,j.message_count,j.reason,j.end,j.partial,j.attempt
           FROM dw_jobs j LEFT JOIN dw_articles a ON a.id=j.id AND a.expires>?
           WHERE j.scope=? AND (j.day=? OR (j.start<? AND j.end>?)) ORDER BY j.start LIMIT 1""",
        (now, scope, str(day), end, start),
    )
    old = matches[0] if matches and not preparing else None
    retry_job = None
    if old and not old[3]:
        async with store.lock:
            if await can_reopen(store.db, scope, old[1], old[5], old[8], str(day), start, end, now):
                retry_job, old = old[0], None
    spans = await store._rows(
        """SELECT start,coalesce(end,?) FROM dw_coverage WHERE scope=? AND consent=? AND start<?
           AND (end IS NULL OR end>?) ORDER BY start""",
        (now, scope, sub[6], cutoff, start),
    )
    covered = bool(any(begin <= start and finish >= cutoff for begin, finish in spans))
    flags = await store._rows(
        "SELECT manual_since,review_since,model_policy FROM dw_subscriptions WHERE scope=?",
        (scope,),
    )
    manual, review, policy = flags[0]
    if policy != 4:
        raise Rejected("provider_consent_changed")
    version = await channel.permitted(scope)
    history_rows = [item for item in rows if item.stamp < eligible_start]
    role_version = version.version
    versions = sorted({item.version for item in rows if type(item.version) is int})
    historical_versions = [value for value in versions if 0 < value < role_version]
    unknown_versions = any(
        type(item.version) is not int or not 0 < item.version <= role_version for item in rows
    )
    partial = (
        (old[7] if old else False)
        or cutoff < end
        or eligible_start > start
        or bool(history_rows)
        or bool(historical_versions)
        or bool(gaps)
        or not covered
    )
    reason = (
        old[5]
        if old
        else "material_unavailable"
        if not any(item.side == "user" for item in rows)
        else "context_over_budget"
        if len(rows) > 1000
        else "role_version_unknown"
        if unknown_versions
        else None
    )
    if not old and len(gaps) >= max(4, len(rows) // 2):
        reason = "material_incomplete"
    quote = remaining = prepared = vault = None
    profile_key = None
    if not old and not reason:
        try:
            async with runtime.provider.open(config) as (profile, model):
                profile_key = profile.key
                if profile_key != sub[3] or profile.currency != config.currency:
                    raise Rejected("provider_consent_changed")
                job = (
                    scope,
                    str(day),
                    zone,
                    start,
                    cutoff,
                    generation,
                    sub[6],
                    role_version,
                    sub[4],
                    sub[5],
                )
                prepared, vault, quote, remaining = await build_writing_plan(
                    channel, sub[0], version, job, config, now, rows, profile, model
                )
                reason = prepared.skip or ("budget_denied" if not remaining["allowed"] else None)
        except Rejected as error:
            reason = str(error)
        except (OSError, ValueError, ModelUnavailable):
            reason = "model_unavailable"
    return dict(
        day=str(day),
        zone=zone,
        start=start,
        end=end,
        cutoff=cutoff,
        eligible_start=eligible_start,
        first=rows[0].stamp if rows else None,
        last=rows[-1].stamp if rows else None,
        count=old[4] if old else len(rows),
        partial=bool(partial),
        capture_gaps=len(gaps),
        existing=old[0] if old else None,
        state=old[1] if old else None,
        article=bool(old and old[3]),
        existing_cutoff=(old[2] or old[6]) if old else None,
        reason=reason,
        reason_code=reason,
        retry_job=retry_job,
        allowed_actions=(
            (["preview_article"] if review else [])
            + (
                ["send_existing"]
                if manual
                and config.delivery
                and sub[0] in config.channels
                and old[1] in {"generated", "partial", "waiting_context", "waiting_limit"}
                and old[5] != "delivery_unknown"
                else []
            )
            if old and old[3]
            else ["generate"]
            if not old and not reason and config.enabled and runtime.provider.approved
            else []
        ),
        quote=quote,
        remaining=remaining,
        included=prepared.counts.get("included_messages", 0)
        if prepared and not prepared.skip
        else 0,
        omitted=len(rows) - prepared.counts.get("included_messages", 0)
        if prepared and not prepared.skip
        else 0,
        prompt_hash=prepared.prompt_hash if prepared else None,
        manual=manual,
        review=review,
        revision=revision,
        snapshot=digest(
            canonical(
                [
                    scope,
                    generation,
                    sub[6],
                    profile_key,
                    str(day),
                    zone,
                    start,
                    end,
                    cutoff,
                    rows,
                    gaps,
                    role_version,
                    prepared.prompt_hash if prepared else None,
                    bundle_hash(prepared) if prepared and not prepared.skip else None,
                    config.model_dump(mode="json", exclude={"auto_enabled", "capture_enabled"}),
                ]
            ).encode()
        ),
        version=role_version,
        versions=versions,
        historical_versions=historical_versions,
        generation=generation,
        consent=sub[6],
        **({"prepared": prepared, "vault": vault} if preparing else {}),
    )


async def build_writing_plan(channel, kind, version, job, config, now, rows, profile, model):
    rates = profile.rates
    cap = MAX_INPUT
    capabilities = getattr(model, "capabilities", None)
    if capabilities and capabilities.context_window:
        cap = min(cap, capabilities.context_window - profile.output)
    unit = max(rates.input, rates.cached or 0, rates.write or 0)
    if not unit or not rates.output:
        raise Rejected("model_unavailable")
    affordable = (config.per_article - rates.cost(0, profile.output)) * 1_000_000 // unit
    if min(cap, affordable) <= 0:
        raise Rejected("budget_denied")
    prepared, vault = await prepare_day(
        channel.bot,
        version,
        job,
        (kind, config, now),
        materials=rows,
        input_limit=min(cap, affordable),
    )
    quote = remaining = None
    if not prepared.skip:
        cost = rates.cost(prepared.input_bound, profile.output)
        quote = dict(
            currency=profile.currency,
            native=cost,
            usd=profile.system_cost(cost),
            input_tokens=prepared.input_bound,
            output_tokens=profile.output,
        )
        remaining = await writing_remaining(channel, job[0], config, profile, quote, now)
    return prepared, vault, quote, remaining


async def writing_remaining(channel, scope, config, profile, quote, now):
    runtime = channel.runtime
    store = channel.bot.store
    day = datetime.fromtimestamp(now, BUSINESS_TZ).date().isoformat()
    central = runtime.control.store
    scope_key = digest(("daily-writer:" + scope).encode())
    [(total, user_total, calls, blocked)] = await central._rows(
        """SELECT coalesce(sum(CASE WHEN currency=? THEN coalesce(actual,reserved) END),0),
                  coalesce(sum(CASE WHEN currency=? AND scope_key=? THEN coalesce(actual,reserved) END),0),
                  count(*),coalesce(max(blocked OR actual>reserved),0) FROM dw_usage
           WHERE day=? AND stage<>'released'""",
        (profile.currency, profile.currency, scope_key, day),
    )
    native, user_native, requests = (
        max(0, n)
        for n in (
            config.daily_budget - total,
            config.per_user - user_total,
            config.daily_requests - calls,
        )
    )
    tokens = quote["input_tokens"] + quote["output_tokens"]
    cost = quote["usd"]
    settings = channel.bot.settings
    local = (
        settings.global_daily_requests,
        settings.global_daily_tokens,
        settings.global_daily_cost_micros,
    )
    shared = channel.bot.budget.global_budget
    groups = [(local, await store.model_budget_totals(day), (1, tokens, cost))]
    user = await store._rows(
        "SELECT requests,tokens,cost FROM model_daily WHERE day=? AND scope=?",
        (day, f"user:{scope}"),
    )
    groups.append(
        (
            (settings.user_daily_requests, settings.user_daily_tokens, 0),
            user[0] if user else (0, 0, 0),
            (1, tokens, cost),
        )
    )
    system_ok = bool(local[2])
    pools = shared.stores if shared else (store,)
    if shared:
        totals = [await item.model_budget_totals(day) for item in pools]
        current = tuple(map(sum, zip(*totals, strict=True)))
        groups.append((shared.limits, current, (1, tokens, cost)))
        system_ok = system_ok and bool(shared.limits[2])
    for limits, used, estimate in groups:
        system_ok = system_ok and all(
            not limit or old + add <= limit
            for limit, old, add in zip(limits, used, estimate, strict=True)
        )
    for pool in pools:
        system_ok = system_ok and not await pool.model_budget_frozen(day)
    return dict(
        native=native,
        user_native=user_native,
        requests=requests,
        allowed=bool(
            not blocked
            and requests
            and system_ok
            and profile.valid_fx(now)
            and quote["native"] <= min(config.per_article, native, user_native)
        ),
    )


async def queue_manual(channel, scope, plan, mode):
    runtime = channel.runtime
    now = runtime.clock()
    revision, config = await runtime.control.config()
    if not config.enabled or not runtime.provider.approved or not runtime.directory.accepting:
        raise Rejected("module_disabled")
    if revision != plan["revision"]:
        raise Rejected("configuration_changed")
    if plan["existing"]:
        if mode != "generate_only":
            if not plan["article"]:
                raise Rejected("article_unavailable")
            outbox = runtime.outboxes[(await channel.subscription(scope))[0]]
            return await outbox.enqueue(plan["existing"], scope, config, "manual")
        return plan["existing"]
    if mode == "send_existing" or plan["reason"]:
        raise Rejected(plan["reason"] or "article_unavailable")
    if mode == "generate_and_send" and not plan["manual"]:
        raise Rejected("manual_delivery_not_consented")
    store = channel.bot.store
    sub = await channel.subscription(scope)
    key = digest(f"{scope}:{plan['day']}".encode())[:24]
    async with store.transaction():
        db = store.db
        valid = await row(
            db,
            """SELECT 1 FROM dw_subscriptions s JOIN users u ON u.id=s.scope WHERE s.scope=?
               AND s.revision=? AND s.model_since IS NOT NULL AND s.model_policy=4 AND u.consent=1 AND u.state='allowed'
               AND (?=0 OR s.manual_since IS NOT NULL)
               AND ?=coalesce((SELECT revision FROM data_generation WHERE user_id=s.scope),'')""",
            (scope, plan["consent"], int(mode == "generate_and_send"), plan["generation"]),
        )
        if not valid or sub is None:
            raise Rejected("authorization_changed")
        existing = await row(
            db,
            """SELECT id,status,reason,attempt FROM dw_jobs
               WHERE scope=? AND (day=? OR (start<? AND end>?))""",
            (scope, plan["day"], plan["end"], plan["start"]),
        )
        if existing:
            if existing[0] != plan["retry_job"] or not await can_reopen(
                db, scope, *existing[1:], plan["day"], plan["start"], plan["end"], now
            ):
                raise Rejected("daily_job_exists")
            if await row(db, "SELECT 1 FROM dw_articles WHERE id=?", (existing[0],)):
                raise Rejected("daily_job_exists")
            await db.execute(
                """UPDATE dw_jobs SET day=?,zone=?,start=?,end=?,generation=?,consent=?,version=?,
                   partial=?,updated=?,trigger='manual',intent=?,cutoff=?,snapshot=?,config_revision=?,
                   message_count=?,status='pending',reason=NULL,attempt=NULL,reserved=NULL
                   WHERE id=?""",
                (
                    plan["day"],
                    plan["zone"],
                    plan["start"],
                    plan["end"],
                    plan["generation"],
                    plan["consent"],
                    plan["version"],
                    int(plan["partial"]),
                    now,
                    "manual" if mode == "generate_and_send" else None,
                    plan["cutoff"],
                    plan["snapshot"],
                    revision,
                    plan["count"],
                    existing[0],
                ),
            )
            return existing[0]
        await db.execute(
            """INSERT INTO dw_jobs(id,scope,day,zone,start,end,generation,consent,version,status,
                partial,created,updated,trigger,intent,cutoff,snapshot,config_revision,message_count)
               VALUES (?,?,?,?,?,?,?,?,?,'pending',?,?,?,'manual',?,?,?,?,?)""",
            (
                key,
                scope,
                plan["day"],
                plan["zone"],
                plan["start"],
                plan["end"],
                plan["generation"],
                plan["consent"],
                plan["version"],
                int(plan["partial"]),
                now,
                now,
                "manual" if mode == "generate_and_send" else None,
                plan["cutoff"],
                plan["snapshot"],
                revision,
                plan["count"],
            ),
        )
    return key


async def available_days(channel, scope, page):
    now = channel.runtime.clock()
    sub = await channel.subscription(scope)
    if not sub:
        return []
    local = ZoneInfo(sub[7])
    today = datetime.fromtimestamp(now, local).date()
    result = []
    for offset in range((page - 1) * 10, min(page * 10, 31)):
        day = today - timedelta(days=offset)
        start, end = window(sub[7], day)
        store = channel.bot.store
        records = await store._rows(
            "SELECT count(*) " + WINDOW,
            window_params(
                scope,
                await store.generation(scope),
                sub[6],
                start,
                min(end, now),
                now,
                max(sub[4], sub[5] or now),
                sub[3],
            ),
        )
        if records[0][0]:
            result.append({"day": str(day), "count": records[0][0]})
    return result


async def auto_control(channel, scope, enabled):
    runtime = channel.runtime
    now = runtime.clock()
    _, config = await runtime.control.config()
    store = channel.bot.store
    sub = await channel.subscription(scope)
    if not sub or enabled and (not sub[10] or sub[5] is None or not await channel.permitted(scope)):
        raise Rejected("auto_delivery_not_consented")
    due = due_at(now, sub[7], config.at, following=True) if enabled else None
    async with store.transaction():
        db = store.db
        updated = await db.execute(
            "UPDATE dw_subscriptions SET auto_due=? WHERE scope=? AND revision=? AND (? IS NULL OR delivery=1)",
            (due, scope, sub[6], due),
        )
        if not updated.rowcount:
            raise Rejected("authorization_changed")
        if not enabled:
            await db.execute(
                """UPDATE dw_jobs SET status='cancelled',reason='auto_disabled',updated=?
                   WHERE scope=? AND trigger='auto' AND status='pending'""",
                (now, scope),
            )
            await db.execute(
                """UPDATE dw_parts SET outcome='cancelled',lease=NULL,instance=NULL WHERE article IN
                   (SELECT id FROM dw_jobs WHERE scope=? AND intent='auto') AND outcome IN
                   ('ready','leased','rejected','waiting_context','waiting_limit','waiting_cooldown')""",
                (scope,),
            )
    return due
