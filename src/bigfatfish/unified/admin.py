"""Same-origin loopback-only administration, independently authenticated from channels."""

import asyncio
import hashlib
import hmac
import math
import secrets
import time
from collections import deque
from pathlib import Path
from typing import Annotated, Literal

from fastapi import APIRouter, Depends, HTTPException, Request, Response
from fastapi.responses import FileResponse
from pydantic import BaseModel, ConfigDict, Field
from starlette.staticfiles import StaticFiles

from ..conversation import EngineProfile
from ..persona.config import DeliveryStyle
from ..persona.registry import MAX_CONFIG_BYTES, load_persona
from ..persona.style import delivery_overrides, save_delivery_override
from .service import CoreService

COOKIE = "bff_admin"
SESSION_SECONDS = 3600
Action = Literal[
    "allow",
    "block",
    "unblock",
    "grant",
    "revoke",
    "enable",
    "disable",
    "reload",
    "rollback",
    "cancel",
    "validate",
    "conversation_engine",
    "conversation_pilot",
    "reply_delivery",
]


class Login(BaseModel):
    model_config = ConfigDict(hide_input_in_errors=True, extra="forbid")
    credential: str = Field(min_length=1, max_length=256)


class Operation(BaseModel):
    model_config = ConfigDict(extra="forbid")
    action: Action
    user: str = Field("", max_length=24, pattern=r"^[a-f0-9]*$")
    persona: str = Field("", max_length=48, pattern=r"^[a-z0-9_-]*$")
    version: int | None = Field(None, ge=1, le=10000)
    task: str = Field("", max_length=32, pattern=r"^[a-f0-9]*$")
    confirmation: str = Field("", max_length=64)
    engine: str = Field("", max_length=48, pattern=r"^[a-z0-9_-]*$")
    engine_profile: EngineProfile | None = None
    pilot: bool = False
    reply_delivery: DeliveryStyle | None = None


def install_admin(app, service: CoreService, key: str, dist: Path | None) -> None:
    bot, store = service.bot, service.bot.store
    route = APIRouter(prefix="/v2/admin")
    key_bytes = key.encode()
    sessions: dict[bytes, tuple[float, str]] = {}
    challenges: dict[str, tuple[float, str, str]] = {}
    attempts: deque[float] = deque()
    sources: dict[str, deque[float]] = {}

    def digest(value: str) -> bytes:
        return hashlib.sha256(value.encode()).digest()

    def alias(user: str) -> str:
        return hmac.new(key_bytes, user.encode(), hashlib.sha256).hexdigest()[:24]

    def origin(request: Request) -> None:
        if (
            request.url.hostname not in {"127.0.0.1", "::1"}
            or request.headers.get("origin") != f"{request.url.scheme}://{request.url.netloc}"
        ):
            raise HTTPException(403, "仅允许本机同源请求")

    async def session(request: Request) -> str:
        now = time.monotonic()
        presented = request.cookies.get(COOKIE, "")
        known = sessions.get(digest(presented))
        if known is None or known[0] <= now:
            raise HTTPException(401, "请登录管理平台")
        return known[1]

    async def change(request: Request, csrf: Annotated[str, Depends(session)]) -> str:
        origin(request)
        if not hmac.compare_digest(request.headers.get("x-csrf-token", "").encode(), csrf.encode()):
            raise HTTPException(403, "会话校验失败")
        return csrf

    @route.post("/login")
    async def login(body: Login, request: Request, response: Response):
        origin(request)
        now = time.monotonic()
        peer = request.client.host if request.client else ""
        if peer not in {"127.0.0.1", "::1"}:
            raise HTTPException(403, "仅允许本机请求")
        source = sources.setdefault(peer, deque())
        for history, limit in ((attempts, 10), (source, 6)):
            while history and history[0] <= now - 60:
                history.popleft()
            if len(history) >= limit:
                raise HTTPException(429, "请稍后重试")
        attempts.append(now)
        source.append(now)
        if not hmac.compare_digest(digest(body.credential), digest(key)):
            raise HTTPException(401, "登录失败")
        for item, expiry in tuple(sessions.items()):
            if expiry[0] <= now:
                sessions.pop(item)
        if len(sessions) >= 16:
            sessions.pop(next(iter(sessions)))
        token, csrf = secrets.token_urlsafe(32), secrets.token_urlsafe(24)
        sessions[digest(token)] = (now + SESSION_SECONDS, csrf)
        response.set_cookie(
            COOKIE,
            token,
            max_age=SESSION_SECONDS,
            httponly=True,
            samesite="strict",
            secure=request.url.scheme == "https",
            path="/v2/admin",
        )
        response.headers["Cache-Control"] = "no-store"
        return {"csrf": csrf}

    @route.get("/session")
    async def current(csrf: Annotated[str, Depends(session)], response: Response):
        response.headers["Cache-Control"] = "no-store"
        return {"csrf": csrf}

    @route.post("/logout")
    async def logout(request: Request, response: Response, _csrf: Annotated[str, Depends(change)]):
        sessions.pop(digest(request.cookies.get(COOKIE, "")), None)
        response.delete_cookie(COOKIE, path="/v2/admin")
        return {"ok": True}

    @route.get("/overview", dependencies=[Depends(session)])
    async def overview():
        users = (await store._rows("SELECT count(*),sum(state='allowed') FROM users"))[0]
        tasks = await store._rows("SELECT channel,phase,count(*) FROM inbound_tasks GROUP BY 1,2")
        model = (
            await store._rows(
                "SELECT coalesce(sum(requests),0),coalesce(sum(tokens),0),coalesce(sum(cost),0) "
                "FROM model_daily WHERE scope='global' AND day=date('now','+8 hours')"
            )
        )[0]
        network = (
            await store._rows(
                "SELECT coalesce(sum(attempts),0),coalesce(sum(cost),0) FROM network_daily "
                "WHERE scope='global' AND day=date('now','+8 hours')"
            )
        )[0]
        counts = {}
        for table in ("memory_items", "quality_feedback", "archive_retry"):
            counts[table] = (await store._rows(f"SELECT count(*) FROM {table}"))[0][0]
        samples = sorted(bot.budget.latencies_ms)
        percentiles = {
            f"p{int(p * 100)}": samples[math.ceil(len(samples) * p) - 1] if samples else None
            for p in (0.5, 0.95)
        }
        return {
            "ready": service.accepting,
            "model_latency": percentiles | {"samples": len(samples)},
            "channels": service.channel_status(),
            "database": (await store._rows("PRAGMA user_version"))[0][0],
            "users": users[0],
            "approved": users[1] or 0,
            "tasks": tasks,
            "model": {"requests": model[0], "tokens": model[1], "micros": model[2]},
            "network": {"requests": network[0], "micros": network[1]},
            "counts": counts,
        }

    @route.get("/users", dependencies=[Depends(session)])
    async def users(
        channel: Literal["qq", "ilink", "unknown"] | None = None,
        state: Literal["pending", "allowed", "blocked"] | None = None,
        offset: int = 0,
    ):
        if not 0 <= offset <= 100_000:
            raise HTTPException(422, "分页超出范围")
        rows = await store._rows(
            """WITH indexed AS (
                SELECT u.id,u.state,u.consent,coalesce(
                  (SELECT min(t.channel) FROM inbound_tasks t WHERE t.user_scope=u.id),'unknown'
                ) AS channel FROM users u
            ) SELECT id,state,consent,channel FROM indexed
              WHERE (? IS NULL OR state=?) AND (? IS NULL OR channel=?)
              ORDER BY id LIMIT 50 OFFSET ?""",
            (state, state, channel, channel, offset),
        )
        return [
            {
                "id": alias(user),
                "state": state,
                "consent": bool(consent),
                "channel": channel,
                "admin": user in bot.settings.admin_ids,
                "grants": sorted(await store.persona_grants(user)),
                "engine_pilots": [
                    row[0]
                    for row in await store._rows(
                        "SELECT persona_id FROM conversation_pilots WHERE user_id=? ORDER BY persona_id",
                        (user,),
                    )
                ],
            }
            for user, state, consent, channel in rows
        ]

    @route.get("/personas", dependencies=[Depends(session)])
    async def personas():
        overrides = await store.persona_availability()
        grants = dict(
            await store._rows("SELECT persona_id,count(*) FROM persona_grants GROUP BY 1")
        )
        entries = bot.personas.registry.entries()
        delivery = delivery_overrides(bot.delivery_file).root
        for item in entries:
            await bot.engine_profile(item.id)
        pilot_counts = dict(
            await store._rows("SELECT persona_id,count(*) FROM conversation_pilots GROUP BY 1")
        )
        return [
            {
                "id": item.id,
                "name": item.name,
                "version": item.version,
                "visibility": item.visibility,
                "enabled": bot.personas.available(item, overrides),
                "granted": grants.get(item.id, 0),
                "conversation_engine": bot.engines.selection(item.id),
                "engine_pilots": pilot_counts.get(item.id, 0),
                "skill_version": f"{item.skill.name}@{item.skill.version}" if item.skill else None,
                "model_configured": bot.model.name,
                "reply_delivery": delivery.get(item.id, item.reply_style).model_dump(
                    include=set(DeliveryStyle.model_fields)
                ),
            }
            for item in entries
        ]

    @route.get("/personas/{identifier}/versions", dependencies=[Depends(session)])
    async def persona_versions(identifier: str):
        registry = bot.personas.registry
        current = registry.get(identifier)
        if not current:
            raise HTTPException(404, "人格不存在")

        def versions():
            verified = {current.version}
            if registry.directory is None:
                return sorted(verified, reverse=True)
            root = registry.directory / "versions"
            if not root.is_dir() or root.is_symlink():
                return sorted(verified, reverse=True)
            for directory in sorted(root.glob("v*"))[:64]:
                candidate = directory / (identifier + ".json")
                if directory.is_symlink() or candidate.is_symlink() or not candidate.is_file():
                    continue
                try:
                    with candidate.open("rb") as file:
                        persona = load_persona(file.read(MAX_CONFIG_BYTES + 1), identifier)
                    if persona.id == identifier and directory.name == f"v{persona.version}":
                        bot.check_role(persona)
                        verified.add(persona.version)
                except (ValueError, OSError):
                    continue
            return sorted(verified, reverse=True)

        return {"current": current.version, "available": await asyncio.to_thread(versions)}

    @route.get("/tasks", dependencies=[Depends(session)])
    async def tasks():
        rows = await store._rows(
            """SELECT id,channel,user_scope,batch_id,phase,created,updated,attempts,
               (SELECT group_concat(outcome, ',') FROM outbound_parts p WHERE p.task_id=t.id)
               FROM inbound_tasks t ORDER BY updated DESC,id LIMIT 100"""
        )
        return [
            dict(
                id=i,
                channel=c,
                user=alias(u),
                batch=b,
                phase=p,
                created=created,
                updated=updated,
                attempts=attempts,
                receipts=outcomes.split(",") if outcomes else [],
            )
            for i, c, u, b, p, created, updated, attempts, outcomes in rows
        ]

    def signature(body: Operation) -> str:
        return body.model_dump_json(exclude={"confirmation"})

    @route.post("/confirmation")
    async def confirmation(body: Operation, csrf: Annotated[str, Depends(change)]):
        now = time.monotonic()
        for challenge, entry in tuple(challenges.items()):
            if entry[0] <= now:
                challenges.pop(challenge)
        if len(challenges) >= 64:
            raise HTTPException(429, "确认操作过多")
        nonce = secrets.token_urlsafe(24)
        challenges[nonce] = (now + 60, csrf, signature(body))
        return {"confirmation": nonce}

    @route.post("/operations")
    async def operate(body: Operation, csrf: Annotated[str, Depends(change)]):
        expected = challenges.pop(body.confirmation, None)
        if (
            not expected
            or expected[0] <= time.monotonic()
            or expected[1:] != (csrf, signature(body))
        ):
            raise HTTPException(409, "请重新确认操作")
        user = None
        if body.action in {"allow", "block", "unblock", "grant", "revoke", "conversation_pilot"}:
            for (identifier,) in await store._rows("SELECT id FROM users"):
                if alias(identifier) == body.user:
                    user = identifier
                    break
            if user is None or (
                user in bot.settings.admin_ids and body.action in {"allow", "block", "unblock"}
            ):
                raise HTTPException(422, "无法修改该用户")
        if body.action in {"allow", "block", "unblock"}:
            status = (
                "blocked"
                if body.action == "block"
                else "allowed"
                if body.action == "allow"
                else "pending"
            )
            await store.set_state(user, status)
            ok = True
        elif body.action == "validate":

            def validate() -> None:
                for persona in bot.personas.registry.load().values():
                    bot.check_role(persona)

            try:
                await asyncio.to_thread(validate)
                ok = True
            except (ValueError, OSError):
                ok = False
        elif body.action in {"conversation_engine", "conversation_pilot"}:
            role = bot.personas.registry.get(body.persona)
            if not role or role.id == "default":
                raise HTTPException(422, "该人格不支持修改引擎")
            if body.action == "conversation_engine":
                profile = body.engine_profile or EngineProfile(engine=body.engine or "legacy")
                vault = bot.plot.load(role)
                if profile.engine not in bot.engines.factories or (
                    (body.engine and body.engine != profile.engine)
                    or (vault and vault.protects(profile.prompt))
                ):
                    raise HTTPException(422, "引擎不可用或有受保护的配置")
                await store.set_conversation_profile(
                    role.id, profile.model_dump_json(), f"{role.id}:{profile.engine}"
                )
                await bot.engine_profile(role.id)
            else:
                state, consent = await store.user(user)
                if body.pilot and (
                    state != "allowed"
                    or not consent
                    or not await bot.personas.permitted(user, role)
                ):
                    raise HTTPException(422, "用户需要已批准、同意且可访问该人格")
                await store.set_conversation_pilot(
                    user, role.id, body.pilot, f"{role.id}:{body.user}:{int(body.pilot)}"
                )
            return {"ok": True}
        elif body.action == "reply_delivery":
            if (
                body.reply_delivery is None
                or body.persona == "default"
                or not bot.personas.registry.get(body.persona)
            ):
                raise HTTPException(422, "该人格不支持修改消息样式")
            try:
                save_delivery_override(bot.delivery_file, body.persona, body.reply_delivery)
                ok = True
            except (OSError, ValueError):
                ok = False
        elif body.action == "cancel":
            ok = bool(
                await store._write(
                    "UPDATE inbound_tasks SET phase='cancelled',payload=NULL,updated=? "
                    "WHERE id=? AND phase='received'",
                    (int(time.time()), body.task),
                )
            )
        else:
            command = {
                "grant": f"grant {body.persona} {user}",
                "revoke": f"revoke {body.persona} {user}",
                "enable": f"enable {body.persona}",
                "disable": f"disable {body.persona}",
                "reload": "reload",
                "rollback": f"rollback {body.persona} {body.version}",
            }[body.action]
            outcome = await bot.personas.admin_command(command)
            ok = outcome.startswith(("权限已更新", "人格配置已重新加载")) or outcome.endswith(
                ("已启用。", "已禁用。")
            )
        await store._write(
            "INSERT INTO admin_audit (action,target,ok,created) VALUES (?,?,?,?)",
            (body.action, body.user or body.persona or body.task, int(ok), int(time.time())),
        )
        if not ok:
            raise HTTPException(422, "操作未生效，请核对用户或人格配置")
        return {"ok": True}

    @route.get("/usage", dependencies=[Depends(session)])
    async def usage(days: Literal["1", "7", "30"] = "1"):
        span = f"-{int(days) - 1} days"
        model = (
            await store._rows(
                "SELECT coalesce(sum(requests),0),coalesce(sum(tokens),0),coalesce(sum(cost),0) "
                "FROM model_daily WHERE scope='global' AND day>=date('now','+8 hours',?)",
                (span,),
            )
        )[0]
        network = (
            await store._rows(
                "SELECT coalesce(sum(attempts),0),coalesce(sum(cost),0) FROM network_daily "
                "WHERE scope='global' AND day>=date('now','+8 hours',?)",
                (span,),
            )
        )[0]
        by_user = await store._rows(
            """WITH stats AS (
                SELECT scope,day,requests,tokens,cost AS model,0 AS web
                FROM model_daily WHERE scope LIKE 'user:%'
                UNION ALL
                SELECT scope,day,0,0,0,cost FROM network_daily WHERE scope LIKE 'user:%'
            )
            SELECT u.id,coalesce((SELECT min(channel) FROM inbound_tasks WHERE user_scope=u.id),'unknown'),
                   sum(requests),sum(tokens),sum(model),sum(web)
            FROM stats JOIN users u ON stats.scope='user:' || u.id
            WHERE stats.day>=date('now','+8 hours',?) AND u.consent=1
            GROUP BY u.id ORDER BY sum(model)+sum(web) DESC,u.id LIMIT 50""",
            (span,),
        )
        input_tokens, output_tokens = (
            await store._rows("SELECT coalesce(sum(input),0),coalesce(sum(output),0) FROM usage")
        )[0]
        by_channel = await store._rows(
            """WITH amounts AS (
                SELECT scope,day,cost AS model,0 AS web FROM model_daily WHERE scope LIKE 'user:%'
                UNION ALL
                SELECT scope,day,0,cost FROM network_daily WHERE scope LIKE 'user:%'
            ), scopes AS (
                SELECT user_scope,min(channel) AS channel FROM inbound_tasks GROUP BY user_scope
            )
            SELECT coalesce(scopes.channel,'unknown'),sum(model),sum(web)
            FROM amounts LEFT JOIN scopes ON amounts.scope='user:'||scopes.user_scope
            WHERE amounts.day>=date('now','+8 hours',?) GROUP BY coalesce(scopes.channel,'unknown')""",
            (span,),
        )
        return {
            "days": int(days),
            "requests": model[0],
            "tokens": model[1],
            "micros": model[2],
            "network_requests": network[0],
            "network_micros": network[1],
            "recorded_tokens": {"input": input_tokens, "output": output_tokens},
            "users": [
                dict(
                    id=alias(user),
                    channel=channel,
                    requests=requests,
                    tokens=tokens,
                    model_micros=m,
                    web_micros=w,
                )
                for user, channel, requests, tokens, m, w in by_user
            ],
            "channels": [
                dict(channel=channel, model_micros=m, web_micros=w) for channel, m, w in by_channel
            ],
        }

    @route.get("/events", dependencies=[Depends(session)])
    async def events():
        rows = await store._rows(
            "SELECT action,target,ok,created FROM admin_audit ORDER BY id DESC LIMIT 100"
        )
        return [dict(action=a, target=t, ok=bool(o), created=c) for a, t, o, c in rows]

    app.include_router(route)
    if dist and (dist / "index.html").is_file() and (dist / "assets").is_dir():
        app.mount("/admin/assets", StaticFiles(directory=dist / "assets"), name="admin-assets")

        @app.get("/admin/")
        async def web():
            return FileResponse(dist / "index.html", headers={"Cache-Control": "no-store"})
