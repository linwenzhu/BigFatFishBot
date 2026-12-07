"""Deterministic day selection and consent-bound commands for Core."""

from datetime import date, datetime, time, timedelta
from zoneinfo import ZoneInfo

from .context import canonical
from .contracts import Rejected
from .pipeline import plan_pipeline
from .skill import WRITING_VERSION, digest
from .storage import provider_binding, row, window


def due_at(stamp, zone, at, *, following=False):
    tz = ZoneInfo(zone)
    local = datetime.fromtimestamp(stamp, tz)
    due = datetime.combine(local.date(), time.fromisoformat(at), tz)
    if following and due.timestamp() <= stamp:
        due += timedelta(days=1)
    return due.timestamp()


async def preflight(
    channel,
    scope,
    day,
    *,
    cutoff=None,
    model_profile=None,
    queued_writing=None,
    material_mode=None,
    extraction_profile=None,
    internal=False,
):
    if material_mode is not None and material_mode not in {"chat", "memory", "literary"}:
        raise Rejected("invalid_material_mode")
    if extraction_profile and material_mode != "literary":
        raise Rejected("unexpected_extraction_profile")
    # A queued task uses the preference and Skill it was confirmed with.
    preparing = queued_writing is not None
    runtime = channel.runtime
    now = runtime.clock()
    revision, config = await runtime.control.config()
    sub = await channel.subscription(scope)
    version = await channel.permitted(scope) if sub and sub[5] is not None else None
    if not version:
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
    rows = await store._rows(
        """SELECT m.source,m.stamp,m.version,m.side FROM dw_material m
           WHERE m.scope=? AND m.generation=? AND m.consent=? AND m.stamp<? AND m.expires>?
             AND (m.stamp>=? OR (m.stamp>=? AND m.history=1 AND EXISTS(
                 SELECT 1 FROM dw_history h WHERE h.scope=m.scope AND h.consent=m.consent
                   AND h.generation=m.generation AND h.profile_key=? AND m.stamp>=h.start AND m.stamp<h.end)))
           ORDER BY m.stamp,m.source LIMIT 1001""",
        (scope, generation, sub[6], cutoff, now, eligible_start, start, sub[3]),
    )
    gaps = await store._rows(
        "SELECT stamp FROM dw_gaps WHERE scope=? AND stamp>=? AND stamp<? ORDER BY stamp",
        (scope, eligible_start, cutoff),
    )
    matches = await store._rows(
        """SELECT j.id,j.status,j.cutoff,a.id IS NOT NULL,j.message_count,j.reason,j.end,j.partial,
                  coalesce(j.profile,j.selected_profile),j.actual_model,j.narration,j.skill_version,
                  j.material_mode,j.extraction_profile
           FROM dw_jobs j LEFT JOIN dw_articles a ON a.id=j.id AND a.expires>?
           WHERE j.scope=? AND (j.day=? OR (j.start<? AND j.end>?)) ORDER BY j.start LIMIT 1""",
        (now, scope, str(day), end, start),
    )
    old = matches[0] if matches and not preparing else None
    spans = await store._rows(
        """SELECT start,coalesce(end,?) FROM dw_coverage WHERE scope=? AND consent=? AND start<?
           AND (end IS NULL OR end>?) ORDER BY start""",
        (now, scope, sub[6], cutoff, start),
    )
    covered = bool(any(begin <= start and finish >= cutoff for begin, finish in spans))
    flags = await store._rows(
        "SELECT manual_since,review_since,model_policy,narration FROM dw_subscriptions WHERE scope=? AND revision=?",
        (scope, sub[6]),
    )
    if not flags:
        raise Rejected("authorization_changed")
    manual, review, policy, preferred = flags[0]
    if old:
        narration, skill_version = old[10:12]
    elif preparing:
        narration, skill_version = queued_writing
    else:
        narration, skill_version = preferred, WRITING_VERSION
    if policy != 4:
        raise Rejected("provider_consent_changed")
    history_rows = [item for item in rows if item[1] < eligible_start]
    role_version = version.version
    versions = sorted({item[2] for item in rows if item[2] is not None})
    historical_versions = [value for value in versions if value != role_version]
    unknown_versions = [
        value
        for value in versions
        if not isinstance(value, int) or value <= 0 or value > role_version
    ]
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
        if not any(item[3] == "user" for item in rows)
        else "context_over_budget"
        if len(rows) > 1000
        else "role_version_unknown"
        if unknown_versions
        else None
    )
    if not old and len(gaps) >= max(4, len(rows) // 2):
        reason = "material_incomplete"
    quote = None
    profile_key = None
    binding = None
    manual_profile = False
    name = (old[8] if old else model_profile) or config.profile
    model_id = old[9] if old else None
    if not old and material_mode is None:
        try:
            selected = config.model_copy(update={"profile": name})
            async with runtime.provider.open(selected) as (profile, _):
                profile_key = profile.key
                model_id = profile.model_id
                manual_profile = getattr(profile, "manual_only", False)
                amount = profile.rates.cost(96000, profile.output)
                quote = dict(
                    currency=profile.currency, native=amount, usd=profile.system_cost(amount)
                )
                async with store.lock:
                    binding = await provider_binding(store.db, scope, profile)
                if not binding or profile.currency != config.currency:
                    reason = reason or (
                        "provider_grant_required" if manual_profile else "provider_consent_changed"
                    )
        except (OSError, ValueError):
            reason = reason or "model_unavailable"
    snapshot = [generation, sub[6], binding, str(day), start, end, cutoff, rows, gaps]
    if skill_version:
        snapshot.extend((narration, skill_version))
    plan = dict(
        day=str(day),
        zone=zone,
        start=start,
        end=end,
        cutoff=cutoff,
        eligible_start=eligible_start,
        first=rows[0][1] if rows else None,
        last=rows[-1][1] if rows else None,
        count=old[4] if old else len(rows),
        partial=bool(partial),
        capture_gaps=len(gaps),
        existing=old[0] if old else None,
        state=old[1] if old else None,
        article=bool(old and old[3]),
        existing_cutoff=(old[2] or old[6]) if old else None,
        reason=reason,
        quote=quote,
        profile=name,
        model=model_id,
        skill_version=skill_version,
        narration=narration,
        profile_key=profile_key,
        binding=binding,
        manual_profile=manual_profile,
        manual=manual,
        review=review,
        revision=revision,
        snapshot=digest(canonical(snapshot).encode()),
        version=role_version,
        versions=versions,
        historical_versions=historical_versions,
        generation=generation,
        consent=sub[6],
        material_mode=(old[12] or "chat") if old else material_mode,
        extraction_profile=old[13] if old else extraction_profile,
    )
    pipeline = None
    if not old and material_mode is not None:
        try:
            pipeline, plan = await plan_pipeline(
                channel,
                scope,
                sub,
                version,
                config,
                plan,
                mode=material_mode,
                extractor_profile=extraction_profile,
            )
        except (OSError, Rejected, ValueError) as error:
            plan.update(
                reason=str(error) if isinstance(error, Rejected) else "material_unavailable"
            )
    return (plan, pipeline) if internal else plan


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
            """SELECT s.narration FROM dw_subscriptions s JOIN users u ON u.id=s.scope WHERE s.scope=?
               AND s.revision=? AND s.model_since IS NOT NULL AND s.model_policy=4 AND u.consent=1 AND u.state='allowed'
               AND (?=0 OR s.manual_since IS NOT NULL)
               AND ?=coalesce((SELECT revision FROM data_generation WHERE user_id=s.scope),'')""",
            (scope, plan["consent"], int(mode == "generate_and_send"), plan["generation"]),
        )
        if not valid or sub is None:
            raise Rejected("authorization_changed")
        if valid[0] != plan["narration"] or plan["skill_version"] != WRITING_VERSION:
            raise Rejected("snapshot_changed")
        if plan["manual_profile"]:
            grant = await row(
                db,
                """SELECT 1 FROM dw_provider_grants WHERE scope=? AND profile=?
                       AND profile_key=? AND consent=? AND grant_id=?""",
                (scope, plan["profile"], plan["profile_key"], plan["consent"], plan["binding"]),
            )
            if not grant:
                raise Rejected("provider_grant_required")
        existing = await row(
            db,
            "SELECT id FROM dw_jobs WHERE scope=? AND (day=? OR (start<? AND end>?))",
            (scope, plan["day"], plan["end"], plan["start"]),
        )
        if existing:
            raise Rejected("daily_job_exists")
        await db.execute(
            """INSERT INTO dw_jobs(id,scope,day,zone,start,end,generation,consent,version,status,
                partial,created,updated,trigger,intent,cutoff,snapshot,config_revision,message_count,
                selected_profile,selected_binding,narration,skill_version,material_mode,extraction_profile)
               VALUES (?,?,?,?,?,?,?,?,?,'pending',?,?,?,'manual',?,?,?,?,?,?,?,?,?,?,?)""",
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
                plan["profile"],
                plan["binding"],
                plan["narration"],
                plan["skill_version"],
                plan["material_mode"],
                plan["extraction_profile"],
            ),
        )
    return key


async def paused_plan(channel, scope, key, model_profile=None):
    store = channel.bot.store
    rows = await store._rows(
        """SELECT day,cutoff,material_mode,selected_profile,extraction_profile,narration,skill_version,
                  generation,consent,version,trigger
           FROM dw_jobs WHERE id=? AND scope=? AND status='paused' AND attempt IS NULL
             AND NOT EXISTS(SELECT 1 FROM dw_articles WHERE id=dw_jobs.id)
             AND NOT EXISTS(SELECT 1 FROM dw_stage_attempts WHERE job=dw_jobs.id
                AND (stage IN ('egress_started','unknown','reserved') OR (purpose='author' AND stage='settled')))""",
        (key, scope),
    )
    if not rows or not rows[0][2] or rows[0][-1] != "manual":
        raise Rejected("generation_not_recoverable")
    stamp, cutoff, mode, previous, extractor, narration, skill, generation, consent, version, _ = (
        rows[0]
    )
    plan = await preflight(
        channel,
        scope,
        date.fromisoformat(stamp),
        cutoff=cutoff,
        material_mode=mode,
        extraction_profile=extractor,
        model_profile=model_profile or previous,
        queued_writing=(narration, skill),
    )
    if (plan["generation"], plan["consent"], plan["version"]) != (generation, consent, version):
        raise Rejected("authorization_changed")
    charged = await channel.runtime.stage_ledger.article_spend(channel, key)
    _, config = await channel.runtime.control.config()
    if charged and not plan["reason"]:
        if plan["materials"].get("cache") != "ready":
            plan["reason"] = "extraction_already_attempted"
        elif charged + plan["quote"]["native"] > config.per_article:
            plan["reason"] = "budget_denied"
    return plan | {"resume_job": key}


async def resume_generation(channel, scope, plan):
    if plan["reason"]:
        raise Rejected(plan["reason"])
    runtime = channel.runtime
    revision, config = await runtime.control.config()
    if revision != plan["revision"] or not config.enabled or not runtime.directory.accepting:
        raise Rejected("configuration_changed")
    changed = await channel.bot.store._write(
        """UPDATE dw_jobs SET status='pending',reason=NULL,snapshot=?,selected_profile=?,selected_binding=?,
           config_revision=?,updated=? WHERE id=? AND scope=? AND generation=? AND consent=?
             AND status='paused' AND attempt IS NULL
             AND NOT EXISTS(SELECT 1 FROM dw_stage_attempts WHERE job=dw_jobs.id
                AND (stage IN ('egress_started','unknown','reserved') OR (purpose='author' AND stage='settled')))""",
        (
            plan["snapshot"],
            plan["profile"],
            plan["binding"],
            revision,
            runtime.clock(),
            plan["resume_job"],
            scope,
            plan["generation"],
            plan["consent"],
        ),
    )
    if not changed:
        raise Rejected("generation_not_recoverable")
    return plan["resume_job"]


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
        records = await channel.bot.store._rows(
            """SELECT count(*) FROM dw_material m WHERE m.scope=? AND m.consent=? AND m.stamp>=?
               AND m.stamp<? AND m.expires>? AND (m.stamp>=? OR (m.history=1 AND EXISTS(
                   SELECT 1 FROM dw_history h WHERE h.scope=m.scope AND h.consent=m.consent
                     AND h.generation=m.generation AND h.profile_key=? AND m.stamp>=h.start AND m.stamp<h.end)))""",
            (scope, sub[6], start, end, now, sub[4], sub[3]),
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
                   ('ready','leased','rejected','waiting_context','waiting_limit')""",
                (scope,),
            )
    return due
