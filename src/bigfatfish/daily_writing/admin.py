"""Authenticated metadata and controls for daily writing."""

from datetime import date, datetime, time, timedelta
from time import monotonic
from typing import Annotated, Literal
from uuid import uuid4
from zoneinfo import ZoneInfo

from fastapi import Depends, HTTPException, Query, Response
from pydantic import BaseModel, ConfigDict, Field

from ..model import ModelUnavailable
from .contracts import Rejected
from .planning import (
    auto_control,
    available_days,
    paused_plan,
    preflight,
    queue_manual,
    resume_generation,
)
from .settings import DailySettings
from .skill import WRITING_VERSION
from .sources import MaterialMode
from .storage import guard, row

Key = Annotated[str, Field(pattern=r"^[a-f0-9]{24}$")]
ProfileName = Annotated[str, Field(pattern=r"^[a-z][a-z0-9_-]{0,47}$")]


class Edit(BaseModel):
    model_config = ConfigDict(extra="forbid")
    revision: int = Field(ge=0)
    config: DailySettings


class Operation(BaseModel):
    model_config = ConfigDict(extra="forbid")
    action: Literal[
        "disable",
        "generate",
        "retry",
        "resume_generation",
        "send_existing",
        "generate_and_send",
        "auto_on",
        "auto_off",
        "cancel_delivery",
        "delete_article",
    ]
    channel: Literal["qq", "ilink"]
    user: Key
    day: date | None = None
    profile: ProfileName | None = None
    material_mode: MaterialMode = "chat"
    extraction_profile: ProfileName | None = None
    article: Key | None = None
    confirmation: str | None = Field(None, pattern=r"^[a-f0-9]{32}$")


def install(route, runtime, session, change, alias):
    confirmations = {}

    async def model_description(config):
        try:
            async with runtime.provider.open(config) as (profile, _):
                return dict(
                    profile=profile.name,
                    endpoint=profile.endpoint,
                    model=profile.model_id,
                    json_mode=True,
                    currency=profile.currency,
                    manual_only=getattr(profile, "manual_only", False),
                    rates={
                        key: getattr(profile.rates, key)
                        for key in ("input", "output", "cached", "write")
                    },
                    output=profile.output,
                )
        except (ModelUnavailable, Rejected, ValueError):
            return None

    async def audit(action, target):
        await runtime.control.store._write(
            "INSERT INTO admin_audit (action,target,ok,created) VALUES (?,?,1,?)",
            ("daily_writing_" + action, target, int(runtime.clock())),
        )

    @route.get("/daily-writing", dependencies=[Depends(session)])
    async def describe(response: Response, page: Annotated[int, Query(ge=1, le=1000)] = 1):
        response.headers["Cache-Control"] = "no-store"
        revision, config = await runtime.control.config()
        entries = []
        total = 0
        now = runtime.clock()
        limit = 20
        for channel in runtime.channels.values():
            store = channel.bot.store
            ((count,),) = await store._rows("SELECT count(*) FROM dw_subscriptions")
            offset = max(0, (page - 1) * limit - total)
            total += count
            capacity = limit - len(entries)
            if not capacity or offset >= count:
                continue
            rows = await store._rows(
                """SELECT s.scope,s.channel,s.since,s.model_since,s.delivery_since,s.timezone,
                          j.id,j.day,j.version,j.status,j.reason,j.message_count,j.partial,j.actual,j.updated,
                          s.auto_due,s.manual_since,s.review_since,j.trigger,j.cutoff,j.currency,j.actual_model,
                          j.material_mode,j.extraction_profile,
                          EXISTS(SELECT 1 FROM dw_parts p WHERE p.article=j.id AND p.outcome='rejected'
                            AND p.attempts<3 AND NOT EXISTS(SELECT 1 FROM dw_parts prev
                            WHERE prev.article=p.article AND prev.position<p.position AND prev.outcome<>'accepted'))
                   FROM dw_subscriptions s LEFT JOIN dw_jobs j ON j.id=(
                       SELECT id FROM dw_jobs WHERE scope=s.scope ORDER BY end DESC LIMIT 1)
                   ORDER BY s.since DESC,s.scope LIMIT ? OFFSET ?""",
                (capacity, offset),
            )
            for raw in rows:
                scope, kind, since, model_since, delivery_since, zone = raw[:6]
                (
                    key,
                    day,
                    version,
                    status,
                    reason,
                    count,
                    partial,
                    actual,
                    updated,
                    auto_due,
                    manual,
                    review,
                    trigger,
                    cutoff,
                    currency,
                    actual_model,
                    material_mode,
                    extraction_profile,
                    retry,
                ) = raw[6:]
                local = ZoneInfo(zone)
                today = datetime.fromtimestamp(now, local).date()
                when = datetime.combine(today, time.fromisoformat(config.at), local)
                if when.timestamp() <= now:
                    when = datetime.combine(
                        today + timedelta(days=1), time.fromisoformat(config.at), local
                    )
                processing = await store._rows(
                    """SELECT g.purpose,g.profile FROM dw_processing_grants g JOIN dw_subscriptions s
                       ON s.scope=g.scope AND s.revision=g.consent WHERE g.scope=? ORDER BY g.purpose,g.profile""",
                    (scope,),
                )
                entries.append(
                    dict(
                        user=alias(scope, kind),
                        channel=kind,
                        since=since,
                        model_since=model_since,
                        delivery_since=delivery_since,
                        timezone=zone,
                        id=key,
                        day=day,
                        version=version,
                        status=status,
                        reason=reason,
                        count=count,
                        partial=bool(partial),
                        micros=actual,
                        updated=updated,
                        retry=bool(retry),
                        auto_due=auto_due,
                        manual_since=manual,
                        review_since=review,
                        trigger=trigger,
                        cutoff=cutoff,
                        currency=currency,
                        actual_model=actual_model,
                        material_mode=material_mode or "chat",
                        extraction_profile=extraction_profile,
                        resume_generation=status == "paused",
                        processing_grants=[
                            {"purpose": use, "profile": name} for use, name in processing
                        ],
                        eligible=(await channel.permitted(scope)) is not None,
                        next_at=when.isoformat(),
                        next_day=str(when.date() - timedelta(days=1)),
                    )
                )
        day = datetime.fromtimestamp(now, ZoneInfo("Asia/Shanghai")).date().isoformat()
        (usage,) = await runtime.control.store._rows(
            """SELECT coalesce(sum(CASE WHEN day=? THEN coalesce(actual,reserved) ELSE 0 END),0),
                      coalesce(sum(coalesce(actual,reserved)),0),sum(day=?),count(*) FROM dw_usage WHERE currency=? AND stage<>'released'""",
            (day, day, config.currency),
        )
        options = getattr(runtime.provider, "options", None)
        profiles = await options(config) if options else []
        extractors = []
        try:
            async with runtime.extractor.open() as (extractor, _):
                extractors.append(
                    {
                        "profile": extractor.name,
                        "model": extractor.model_id,
                        "currency": extractor.currency,
                        "verified": True,
                        "verification": "local_contract",
                    }
                )
        except (Rejected, OSError, ValueError):
            pass
        return dict(
            material_modes=["chat", "memory", "literary"],
            extractors=extractors,
            revision=revision,
            config=config.model_dump(mode="json"),
            approved=runtime.provider.approved,
            model=await model_description(config),
            skill_version=WRITING_VERSION,
            profiles=profiles,
            entries=entries,
            total=total,
            usage={
                "today_micros": usage[0],
                "retained_micros": usage[1],
                "today_requests": usage[2] or 0,
                "retained_requests": usage[3],
            },
            capabilities={
                "qq": "ready"
                if runtime.outbox.supported
                and runtime.outbox.service.channel_status("qq")["qq"]["online"]
                else "unavailable",
                "ilink": "conditional"
                if runtime.outboxes["ilink"].service.channel_status("ilink")["ilink"]["online"]
                else "waiting_context",
            },
        )

    @route.post("/daily-writing/config", dependencies=[Depends(change)])
    async def configure(body: Edit):
        config = body.config
        if config.enabled:
            if not runtime.provider.approved:
                raise HTTPException(409, "缺少独立部署批准")
            if not (
                0 < config.per_article <= config.per_user <= config.daily_budget
                and config.daily_requests > 0
            ):
                raise HTTPException(422, "请配置单篇、单用户、全局预算及每日请求数")
            description = await model_description(config)
            if (
                not description
                or description["currency"] != config.currency
                or description["manual_only"]
            ):
                raise HTTPException(409, "创作模型身份、端点、能力或价格未核实")
            settings = runtime.directory.primary.bot.settings
            coordinator = runtime.directory.primary.bot.budget.global_budget
            if not settings.global_daily_cost_micros or (coordinator and not coordinator.limits[2]):
                raise HTTPException(409, "系统总费用上限未设置")
        if not await runtime.control.configure(body.revision, config):
            raise HTTPException(409, "配置已变更，请重新加载")
        now = runtime.clock()
        for channel in runtime.channels.values():
            await channel.storage.apply_limits(config, now)
        await audit("configure", "settings")
        return {"ok": True}

    async def resolve(kind, user):
        if runtime.directory.isolated and kind not in runtime.channels:
            raise HTTPException(404, "渠道不可用")
        channel = runtime.directory.route(kind).daily
        scopes = await channel.bot.store._rows(
            "SELECT scope FROM dw_subscriptions WHERE channel=?", (kind,)
        )
        for (scope,) in scopes:
            if alias(scope, kind) == user:
                return channel, scope
        raise HTTPException(404, "订阅不存在")

    def problem(error):
        return HTTPException(409, str(error))

    def public_plan(plan):
        return {
            key: value
            for key, value in plan.items()
            if key not in {"snapshot", "generation", "consent", "profile_key", "binding"}
        }

    @route.get("/daily-writing/dates", dependencies=[Depends(session)])
    async def dates(
        channel: Literal["qq", "ilink"],
        user: Key,
        response: Response,
        page: Annotated[int, Query(ge=1, le=4)] = 1,
    ):
        response.headers["Cache-Control"] = "no-store"
        owner, scope = await resolve(channel, user)
        return {"dates": await available_days(owner, scope, page)}

    @route.get("/daily-writing/preview", dependencies=[Depends(session)])
    async def preview(
        channel: Literal["qq", "ilink"],
        user: Key,
        response: Response,
        day: date | None = None,
        profile: ProfileName | None = None,
        material_mode: MaterialMode = "chat",
        extraction_profile: ProfileName | None = None,
    ):
        response.headers["Cache-Control"] = "no-store"
        owner, scope = await resolve(channel, user)
        try:
            plan = await preflight(
                owner,
                scope,
                day,
                model_profile=profile,
                material_mode=material_mode,
                extraction_profile=extraction_profile,
            )
        except Rejected as error:
            raise problem(error) from None
        return public_plan(plan)

    @route.get("/daily-writing/article", dependencies=[Depends(session)])
    async def download_article(
        channel: Literal["qq", "ilink"], user: Key, article: Key, response: Response
    ):
        response.headers["Cache-Control"] = "no-store"
        owner, scope = await resolve(channel, user)
        if not await owner.permitted(scope):
            raise HTTPException(404, "作品不可用")
        records = await owner.bot.store._rows(
            """SELECT a.title,a.body,a.genre,j.day,j.cutoff FROM dw_articles a JOIN dw_jobs j ON j.id=a.id
               JOIN dw_subscriptions s ON s.scope=j.scope AND s.revision=j.consent JOIN users u ON u.id=s.scope
               WHERE a.id=? AND s.scope=? AND s.channel=? AND u.consent=1 AND u.state='allowed'
               AND a.expires>? AND s.review_since IS NOT NULL AND s.model_since IS NOT NULL
               AND j.generation=coalesce((SELECT revision FROM data_generation WHERE user_id=s.scope),'')""",
            (article, scope, channel, runtime.clock()),
        )
        if not records:
            raise HTTPException(404, "作品不可用或未获读稿授权")
        return dict(zip(("title", "body", "genre", "day", "cutoff"), records[0], strict=True))

    @route.post("/daily-writing/confirm")
    async def confirm(body: Operation, csrf: Annotated[str, Depends(change)]):
        channel, scope = await resolve(body.channel, body.user)
        stamp = monotonic()
        for key in [key for key, value in confirmations.items() if value[0] <= stamp]:
            confirmations.pop(key)
        if len(confirmations) >= 256:
            raise HTTPException(429, "待确认操作过多")
        try:
            if body.action == "resume_generation":
                if not body.article:
                    raise Rejected("generation_not_recoverable")
                plan = await paused_plan(channel, scope, body.article, body.profile)
            else:
                plan = (
                    await preflight(
                        channel,
                        scope,
                        body.day,
                        model_profile=body.profile,
                        material_mode=body.material_mode,
                        extraction_profile=body.extraction_profile,
                    )
                    if body.action
                    in {
                        "generate",
                        "generate_and_send",
                        "send_existing",
                    }
                    else None
                )
        except Rejected as error:
            raise problem(error) from None
        rev = await runtime.revision()
        token = uuid4().hex
        confirmations[token] = (
            stamp + 60,
            csrf,
            body.model_dump(exclude={"confirmation"}),
            rev,
            plan,
        )
        payload = {"confirmation": token}
        if plan:
            payload["preview"] = public_plan(plan)
        return payload

    @route.post("/daily-writing/operation")
    async def operation(body: Operation, csrf: Annotated[str, Depends(change)]):
        saved = confirmations.pop(body.confirmation, None)
        if (
            not saved
            or saved[0] < monotonic()
            or saved[1:3] != (csrf, body.model_dump(exclude={"confirmation"}))
            or saved[3] != await runtime.revision()
        ):
            raise HTTPException(409, "请重新确认操作")
        channel, scope = await resolve(body.channel, body.user)
        outbox = runtime.outboxes[body.channel]
        key = None
        try:
            if body.action == "disable":
                await channel.storage.disable(scope)
            elif body.action in {"auto_on", "auto_off"}:
                await auto_control(channel, scope, body.action == "auto_on")
            elif body.action == "resume_generation" and body.article:
                current = await paused_plan(channel, scope, body.article, body.profile)
                if current != saved[4]:
                    raise Rejected("snapshot_changed")
                key = await resume_generation(channel, scope, current)
            elif body.action in {"generate", "generate_and_send", "send_existing"}:
                expected = saved[4]
                current = await preflight(
                    channel,
                    scope,
                    date.fromisoformat(expected["day"]),
                    cutoff=expected["cutoff"],
                    model_profile=body.profile,
                    material_mode=body.material_mode,
                    extraction_profile=body.extraction_profile,
                )
                if current != expected:
                    raise Rejected("snapshot_changed")
                key = await queue_manual(
                    channel,
                    scope,
                    current,
                    "generate_only" if body.action == "generate" else body.action,
                )
            elif body.action == "cancel_delivery" and body.article:
                if not await outbox.cancel(body.article, scope):
                    raise Rejected("article_unavailable")
            elif body.action == "delete_article" and body.article:
                store = channel.bot.store
                async with store.transaction():
                    db = store.db
                    allowed = await row(
                        db,
                        """SELECT j.generation,j.consent,s.review_since FROM dw_jobs j
                               JOIN dw_subscriptions s ON s.scope=j.scope WHERE j.id=? AND j.scope=?""",
                        (body.article, scope),
                    )
                    if not allowed or not allowed[2] or not await guard(db, scope, *allowed[:2]):
                        raise Rejected("article_unavailable")
                    await db.execute("DELETE FROM dw_articles WHERE id=?", (body.article,))
                    await db.execute(
                        "UPDATE dw_jobs SET status='cancelled',reason='admin_deleted' WHERE id=?",
                        (body.article,),
                    )
            elif (
                body.action != "retry"
                or not body.article
                or not await outbox.retry(body.article, scope)
            ):
                raise Rejected("no_definitive_rejection")
        except Rejected as error:
            raise problem(error) from None
        await audit(body.action, body.user)
        return {
            "ok": True,
            "id": key,
            "already_delivered": bool(saved[4] and saved[4]["state"] == "delivered"),
        }
