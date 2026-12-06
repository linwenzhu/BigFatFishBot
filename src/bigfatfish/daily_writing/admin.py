"""Authenticated metadata and controls for daily writing."""

from datetime import datetime, time, timedelta
from time import monotonic
from typing import Annotated, Literal
from uuid import uuid4
from zoneinfo import ZoneInfo

from fastapi import Depends, HTTPException, Query, Response
from pydantic import BaseModel, ConfigDict, Field

from ..model import ModelUnavailable
from .contracts import Rejected
from .settings import DailySettings
from .storage import window

Key = Annotated[str, Field(pattern=r"^[a-f0-9]{24}$")]


class Edit(BaseModel):
    model_config = ConfigDict(extra="forbid")
    revision: int = Field(ge=0)
    config: DailySettings


class Operation(BaseModel):
    model_config = ConfigDict(extra="forbid")
    action: Literal["disable", "generate", "retry"]
    channel: Literal["qq", "ilink"]
    user: Key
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
                key, day, version, status, reason, count, partial, actual, updated, retry = raw[6:]
                local = ZoneInfo(zone)
                today = datetime.fromtimestamp(now, local).date()
                when = datetime.combine(today, time.fromisoformat(config.at), local)
                if when.timestamp() <= now:
                    when = datetime.combine(
                        today + timedelta(days=1), time.fromisoformat(config.at), local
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
                        retry=bool(retry and kind == "qq"),
                        eligible=(await channel.permitted(scope)) is not None,
                        next_at=when.isoformat(),
                        next_day=str(when.date() - timedelta(days=1)),
                    )
                )
        day = datetime.fromtimestamp(now, ZoneInfo("Asia/Shanghai")).date().isoformat()
        (usage,) = await runtime.control.store._rows(
            """SELECT coalesce(sum(CASE WHEN day=? THEN coalesce(actual,reserved) ELSE 0 END),0),
                      coalesce(sum(coalesce(actual,reserved)),0),sum(day=?),count(*) FROM dw_usage WHERE currency=?""",
            (day, day, config.currency),
        )
        options = getattr(runtime.provider, "options", None)
        profiles = await options(config) if options else []
        return dict(
            revision=revision,
            config=config.model_dump(mode="json"),
            approved=runtime.provider.approved,
            model=await model_description(config),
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
                "ilink": "unsupported",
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
            if not description or description["currency"] != config.currency:
                raise HTTPException(409, "创作模型身份、端点、能力或价格未核实")
            settings = runtime.directory.primary.bot.settings
            coordinator = runtime.directory.primary.bot.budget.global_budget
            if not settings.global_daily_cost_micros or (coordinator and not coordinator.limits[2]):
                raise HTTPException(409, "系统总费用上限未设置")
        if "ilink" in config.channels:
            raise HTTPException(422, "iLink 主动发送不可用")
        if not await runtime.control.configure(body.revision, config):
            raise HTTPException(409, "配置已变更，请重新加载")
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

    @route.get("/daily-writing/preview", dependencies=[Depends(session)])
    async def preview(channel: Literal["qq", "ilink"], user: Key, response: Response):
        response.headers["Cache-Control"] = "no-store"
        owner, scope = await resolve(channel, user)
        sub = await owner.subscription(scope)
        if not sub:
            raise HTTPException(404, "订阅不存在")
        now = runtime.clock()
        zone = sub[7]
        day = datetime.fromtimestamp(now, ZoneInfo(zone)).date() - timedelta(days=1)
        start, end = window(zone, day)
        ((count,),) = await owner.bot.store._rows(
            """SELECT count(*) FROM dw_material WHERE scope=? AND stamp>=? AND stamp<?
               AND consent=? AND expires>?""",
            (scope, start, end, sub[6], now),
        )
        role = await owner.permitted(scope)
        return {
            "day": str(day),
            "count": count,
            "version": role.version if role else None,
            "eligible": bool(role and sub[5] and start < end),
        }

    @route.post("/daily-writing/confirm")
    async def confirm(body: Operation, csrf: Annotated[str, Depends(change)]):
        await resolve(body.channel, body.user)
        now = monotonic()
        for key in [key for key, value in confirmations.items() if value[0] <= now]:
            confirmations.pop(key)
        if len(confirmations) >= 256:
            raise HTTPException(429, "待确认操作过多")
        token = uuid4().hex
        confirmations[token] = now + 60, csrf, body.model_dump(exclude={"confirmation"})
        return {"confirmation": token}

    @route.post("/daily-writing/operation")
    async def operation(body: Operation, csrf: Annotated[str, Depends(change)]):
        saved = confirmations.pop(body.confirmation, None)
        if (
            not saved
            or saved[0] < monotonic()
            or saved[1:] != (csrf, body.model_dump(exclude={"confirmation"}))
        ):
            raise HTTPException(409, "请重新确认操作")
        channel, scope = await resolve(body.channel, body.user)
        if body.action == "disable":
            await channel.storage.disable(scope)
        elif body.action == "generate":
            key = await runtime.schedule(channel, scope, manual=True, execute=False)
            if not key:
                raise HTTPException(409, "当前无法排入昨日创作任务")
        elif (
            body.channel != "qq"
            or not body.article
            or not await runtime.outbox.retry(body.article, scope)
        ):
            raise HTTPException(409, "没有可重试的明确拒绝分片")
        await audit(body.action, body.user)
        return {"ok": True}
