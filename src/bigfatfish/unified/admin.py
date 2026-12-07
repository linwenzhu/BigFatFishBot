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
from ..daily_writing.admin import install as install_daily_writing
from ..persona.config import DeliveryStyle
from ..persona.registry import MAX_CONFIG_BYTES, load_persona
from ..persona.style import delivery_overrides, save_delivery_override
from ..providers.config import Identifier
from ..quality_platform import FORMATS, CandidateKind, QualityFilter, Review
from .admin_auth import (
    REMEMBER_SECONDS,
    SESSION_SECONDS,
    AdminCredentials,
    AdminSessions,
    load_credentials,
    sessions_path,
)
from .admin_quality import AdminQuality
from .directory import CoreDirectory
from .runtime_control import RuntimeControl, RuntimeControlError

COOKIE = "bff_admin"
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
    "restart_adapter",
    "quality_review",
    "quality_candidate",
    "quality_export",
    "model_probe",
    "model_switch",
    "model_rollback",
    "runtime_switch",
]


class Login(BaseModel):
    model_config = ConfigDict(hide_input_in_errors=True, extra="forbid")
    credential: str | None = Field(None, max_length=256)
    username: str | None = Field(None, max_length=64)
    password: str | None = Field(None, max_length=128)
    remember: bool = False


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
    channel: Literal["qq", "ilink"] | None = None
    quality_filter: QualityFilter | None = None
    quality_review: Review | None = None
    quality_format: FORMATS = "json"
    quality_raw: bool = False
    candidate_kind: CandidateKind | None = None
    model_profile: Identifier | None = None
    model_provider: Identifier | None = None
    runtime: Literal["legacy", "pi"] | None = None


def install_admin(
    app,
    directory: CoreDirectory,
    key: str,
    dist: Path | None,
    auth_file: Path | None = None,
) -> None:
    service = directory.primary
    bot, store = service.bot, service.bot.store
    scopes = tuple(
        (name if directory.isolated else None, item) for name, item in directory.services.items()
    )
    route = APIRouter(prefix="/v2/admin")
    auth_file = auth_file or (bot.settings.data_dir / "admin-auth.json")
    try:
        initial = load_credentials(auth_file)
    except (OSError, ValueError):
        initial = None
    credential_seen = auth_file.exists() or initial is not None
    key_bytes = key.encode() or (initial.secret if initial else b"bff-admin")
    legacy_enabled = bool(key and bot.settings.admin_legacy_key_enabled)

    def current_credentials() -> AdminCredentials | None:
        nonlocal credential_seen
        try:
            credentials = load_credentials(auth_file)
        except (OSError, ValueError):
            raise HTTPException(503, "本机管理凭证不可用") from None
        if credentials is None and credential_seen:
            raise HTTPException(503, "本机管理凭证不可用")
        credential_seen |= credentials is not None
        return credentials

    def session_epoch(credentials: AdminCredentials | None) -> str:
        generation = (
            str(credentials.epoch).encode() + credentials.secret if credentials else b"legacy-only"
        )
        return hashlib.sha256(generation).hexdigest()

    sessions = AdminSessions(sessions_path(auth_file))
    runtime_control = RuntimeControl(
        directory,
        bot.settings.data_dir / "agent-runtime.json",
        legacy_paths=[
            item.bot.settings.data_dir / "agent-runtime.json"
            for item in directory.services.values()
        ],
    )
    challenges: dict[str, tuple[float, str, str]] = {}
    attempts: deque[float] = deque()
    sources: dict[str, deque[float]] = {}

    def digest(value: str) -> bytes:
        return hashlib.sha256(value.encode()).digest()

    def alias(user: str, channel: str | None = None) -> str:
        scope = f"{channel}:{user}" if channel else user
        return hmac.new(key_bytes, scope.encode(), hashlib.sha256).hexdigest()[:24]

    def origin(request: Request) -> None:
        if (
            request.url.hostname not in {"127.0.0.1", "::1"}
            or request.headers.get("origin") != f"{request.url.scheme}://{request.url.netloc}"
        ):
            raise HTTPException(403, "仅允许本机同源请求")

    def require_local(request: Request) -> None:
        peer = request.client.host if request.client else ""
        if peer not in {"127.0.0.1", "::1"} or request.url.hostname not in {"127.0.0.1", "::1"}:
            raise HTTPException(403, "仅允许本机请求")

    async def session(request: Request) -> str:
        require_local(request)
        presented = request.cookies.get(COOKIE, "")
        csrf = sessions.get(
            presented, epoch=session_epoch(current_credentials()), legacy_enabled=legacy_enabled
        )
        if csrf is None:
            raise HTTPException(401, "请登录管理平台")
        return csrf

    async def change(request: Request, csrf: Annotated[str, Depends(session)]) -> str:
        origin(request)
        if not hmac.compare_digest(request.headers.get("x-csrf-token", "").encode(), csrf.encode()):
            raise HTTPException(403, "会话校验失败")
        return csrf

    quality = AdminQuality(directory, alias)
    quality.install(route, session)
    install_daily_writing(route, directory.daily, session, change, alias)

    @route.post("/login")
    async def login(body: Login, request: Request, response: Response):
        origin(request)
        now = time.monotonic()
        require_local(request)
        peer = request.client.host
        source = sources.setdefault(peer, deque())
        for history, limit in ((attempts, 10), (source, 6)):
            while history and history[0] <= now - 60:
                history.popleft()
            if len(history) >= limit:
                raise HTTPException(429, "请稍后重试")
        attempts.append(now)
        source.append(now)
        credentials = current_credentials()
        epoch = session_epoch(credentials)
        method = "password"
        if body.credential is not None:
            method = "legacy_key"
            matched = legacy_enabled and hmac.compare_digest(digest(body.credential), digest(key))
            await store._write(
                "INSERT INTO admin_audit (action,target,ok,created) VALUES (?,?,?,?)",
                ("legacy_key_login", "local_admin", int(matched), int(time.time())),
            )
            if not matched:
                raise HTTPException(401, "登录失败")
            username = "admin"
        else:
            if credentials is None or not body.username or body.password is None:
                raise HTTPException(401, "本机尚未设置管理密码")
            if not hmac.compare_digest(
                body.username.encode(), credentials.username.encode()
            ) or not await asyncio.to_thread(credentials.verify, body.password):
                raise HTTPException(401, "用户名或密码错误")
            username = credentials.username
        if epoch != session_epoch(current_credentials()):
            raise HTTPException(401, "管理凭证已轮换，请重新登录")
        seconds = REMEMBER_SECONDS if body.remember else SESSION_SECONDS
        token, csrf = secrets.token_urlsafe(32), secrets.token_urlsafe(24)
        sessions.add(
            token,
            csrf,
            seconds=seconds,
            epoch=epoch,
            username=username,
            method=method,
            remember=body.remember,
            now=time.time(),
        )
        response.set_cookie(
            COOKIE,
            token,
            max_age=seconds if body.remember else None,
            httponly=True,
            samesite="strict",
            secure=request.url.scheme == "https",
            path="/v2/admin",
        )
        response.headers["Cache-Control"] = "no-store"
        return {"csrf": csrf, "username": username, "remember": body.remember}

    @route.get("/session")
    async def current(csrf: Annotated[str, Depends(session)], response: Response):
        response.headers["Cache-Control"] = "no-store"
        return {"csrf": csrf}

    @route.get("/runtime", dependencies=[Depends(session)])
    async def runtime(response: Response):
        response.headers["Cache-Control"] = "no-store"
        snapshot = runtime_control.describe()
        writing_usage = await store._rows(
            """SELECT currency,count(*),sum(reserved),sum(actual),count(actual)
               FROM dw_usage WHERE created>=? AND stage IN ('egress_started','settled','legacy')
               GROUP BY currency""",
            (time.time() - bot.runtime_metrics.window_seconds,),
        )
        return {
            **snapshot,
            "active": snapshot["effective_runtime"],
            "legacy": True,
            "writing_costs": {
                currency: {
                    "requests": count,
                    "reserved_at_dispatch": reserved,
                    "known": known,
                    "known_count": known_count,
                }
                for currency, count, reserved, known, known_count in writing_usage
            },
        }

    @route.get("/models", dependencies=[Depends(session)])
    async def models(response: Response):
        response.headers["Cache-Control"] = "no-store"
        control = directory.model_control
        return (
            await control.describe(directory)
            if control
            else {
                "active": getattr(bot.model, "provider", "demo"),
                "previous": None,
                "profiles": [],
                "can_probe": False,
                "can_switch": False,
            }
        )

    @route.post("/logout")
    async def logout(request: Request, response: Response, _csrf: Annotated[str, Depends(change)]):
        sessions.remove(request.cookies.get(COOKIE, ""))
        response.delete_cookie(COOKIE, path="/v2/admin")
        return {"ok": True}

    @route.get("/overview", dependencies=[Depends(session)])
    async def overview():
        if directory.isolated:
            channels = {}
            tasks = []
            counts = dict.fromkeys(("memory_items", "quality_feedback", "archive_retry"), 0)
            for name, item in directory.services.items():
                local = item.bot.store
                users, approved = (
                    await local._rows("SELECT count(*),sum(state='allowed') FROM users")
                )[0]
                phases = await local._rows(
                    "SELECT phase,count(*) FROM inbound_tasks WHERE channel=? GROUP BY 1", (name,)
                )
                today, bad = (
                    await local._rows(
                        "SELECT count(*),sum(phase IN ('failed','unknown')) FROM inbound_tasks "
                        "WHERE channel=? AND date(created,'unixepoch','+8 hours')=date('now','+8 hours')",
                        (name,),
                    )
                )[0]
                model = (
                    await local._rows(
                        "SELECT sum(requests),sum(tokens),sum(cost) FROM model_daily "
                        "WHERE scope='global' AND day=date('now','+8 hours')"
                    )
                )[0]
                network = (
                    await local._rows(
                        "SELECT sum(attempts),sum(cost) FROM network_daily "
                        "WHERE scope='global' AND day=date('now','+8 hours')"
                    )
                )[0]
                channels[name] = item.channel_status(name)[name] | {
                    "users": users,
                    "approved": approved or 0,
                    "today": today,
                    "backlog": sum(n for phase, n in phases if phase in {"processing", "received"}),
                    "error_rate": (bad or 0) / today if today else 0,
                    "model": dict(
                        zip(("requests", "tokens", "micros"), (v or 0 for v in model), strict=True)
                    ),
                    "network": dict(
                        zip(("requests", "micros"), (v or 0 for v in network), strict=True)
                    ),
                    "database": (await local._rows("PRAGMA user_version"))[0][0],
                    "model_limits": [
                        item.bot.settings.global_daily_requests,
                        item.bot.settings.global_daily_tokens,
                        item.bot.settings.global_daily_cost_micros,
                    ],
                }
                tasks.extend((name, phase, n) for phase, n in phases)
                for table in counts:
                    counts[table] += (await local._rows(f"SELECT count(*) FROM {table}"))[0][0]
            samples = sorted(ms for _, item in scopes for ms in item.bot.budget.latencies_ms)
            return {
                "ready": directory.accepting,
                "channels": channels,
                "tasks": tasks,
                "counts": counts,
                "release": directory.release,
                "scope": "dual",
                "global_model_limits": list(bot.budget.global_budget.limits),
                "users": sum(row["users"] for row in channels.values()),
                "approved": sum(row["approved"] for row in channels.values()),
                "database": min(row["database"] for row in channels.values()),
                "model": {
                    k: sum(row["model"][k] for row in channels.values())
                    for k in ("requests", "tokens", "micros")
                },
                "network": {
                    k: sum(row["network"][k] for row in channels.values())
                    for k in ("requests", "micros")
                },
                "model_latency": {
                    f"p{int(p * 100)}": samples[math.ceil(len(samples) * p) - 1]
                    if samples
                    else None
                    for p in (0.5, 0.95)
                }
                | {"samples": len(samples)},
            }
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
        if directory.isolated:
            selected = []
            for name, item in scopes:
                if channel and channel != name:
                    continue
                local = item.bot.store
                rows = await local._rows(
                    "SELECT id,state,consent FROM users WHERE (? IS NULL OR state=?) ORDER BY id LIMIT ?",
                    (state, state, offset + 50),
                )
                selected.extend((name, item, *row) for row in rows)
            return [
                dict(
                    id=alias(user, name),
                    channel=name,
                    state=user_state,
                    consent=bool(consent),
                    admin=user in item.bot.settings.admin_ids,
                    grants=sorted(await item.bot.store.persona_grants(user)),
                    engine_pilots=[
                        r[0]
                        for r in await item.bot.store._rows(
                            "SELECT persona_id FROM conversation_pilots WHERE user_id=? ORDER BY persona_id",
                            (user,),
                        )
                    ],
                )
                for name, item, user, user_state, consent in selected[offset : offset + 50]
            ]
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
        grants, pilot_counts = {}, {}
        for _, item in scopes:
            for table, counts in (
                ("persona_grants", grants),
                ("conversation_pilots", pilot_counts),
            ):
                for key, n in await item.bot.store._rows(
                    f"SELECT persona_id,count(*) FROM {table} GROUP BY 1"
                ):
                    counts[key] = counts.get(key, 0) + n
        entries = bot.personas.registry.entries()
        delivery = delivery_overrides(bot.delivery_file).root
        for item in entries:
            await bot.engine_profile(item.id)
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
                "reply_delivery": (
                    item.reply_style
                    if item.id == "default"
                    else delivery.get(item.id, item.reply_style)
                ).model_dump(include=set(DeliveryStyle.model_fields)),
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
    async def tasks(channel: Literal["qq", "ilink"] | None = None):
        rows = []
        for name, item in scopes:
            if name and channel and name != channel:
                continue
            rows.extend(
                await item.bot.store._rows(
                    """SELECT id,channel,user_scope,batch_id,phase,created,updated,attempts,
                   (SELECT group_concat(outcome, ',') FROM
                       (SELECT outcome FROM outbound_parts p WHERE p.task_id=t.id ORDER BY position))
                   FROM inbound_tasks t WHERE (? IS NULL OR channel=?) ORDER BY updated DESC,id LIMIT 100""",
                    (channel, channel),
                )
            )
        return [
            dict(
                id=i,
                channel=c,
                user=alias(u, c if directory.isolated else None),
                batch=b,
                phase=p,
                created=created,
                updated=updated,
                attempts=attempts,
                receipts=outcomes.split(",") if outcomes else [],
            )
            for i, c, u, b, p, created, updated, attempts, outcomes in sorted(
                rows, key=lambda row: (-row[6], row[0])
            )[:100]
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
        if body.action in {"quality_review", "quality_candidate", "quality_export"}:
            return await quality.operation(body)
        if body.action == "runtime_switch":
            target = body.runtime
            if target not in {"legacy", "pi"}:
                raise HTTPException(422, "请选择 legacy 或 pi")
            try:
                snapshot = await runtime_control.switch(target)
            except RuntimeControlError as error:
                raise HTTPException(409, str(error)) from None
            await store._write(
                "INSERT INTO admin_audit (action,target,ok,created) VALUES (?,?,?,?)",
                ("runtime_switch", target, 1, int(time.time())),
            )
            return {
                "ok": True,
                "active": snapshot["effective_runtime"],
                "configured": snapshot["configured_runtime"],
                "effective": snapshot["effective_runtime"],
            }
        if body.action in {"model_probe", "model_switch", "model_rollback"}:
            control = directory.model_control
            name = body.model_profile or body.model_provider
            ok = False
            if control and name and not (body.model_profile and body.model_provider):
                try:
                    ok = (
                        await control.probe(name)
                        if body.action == "model_probe"
                        else await control.switch(
                            name, directory, rollback=body.action == "model_rollback"
                        )
                    )
                except (OSError, ValueError):
                    pass
            await store._write(
                "INSERT INTO admin_audit (action,target,ok,created) VALUES (?,?,?,?)",
                (body.action, name or "", int(ok), int(time.time())),
            )
            if not ok:
                raise HTTPException(409, "请核对配置、模型目录、费用上限或等待两端任务结束")
            return {"ok": True, "active": control.active}
        user = None
        actor = bot
        target_store = store
        if body.channel and directory.isolated:
            actor = directory.route(body.channel).bot
            target_store = actor.store
        if body.action in {"allow", "block", "unblock", "grant", "revoke", "conversation_pilot"}:
            for name, item in scopes:
                if body.channel and name and body.channel != name:
                    continue
                local = item.bot.store
                user = next(
                    (
                        i
                        for (i,) in await local._rows("SELECT id FROM users")
                        if alias(i, name) == body.user
                    ),
                    None,
                )
                if user is not None:
                    actor, target_store = item.bot, local
                    break
            if user is None or (
                user in actor.settings.admin_ids and body.action in {"allow", "block", "unblock"}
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
            await target_store.set_state(user, status)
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
                state, consent = await target_store.user(user)
                if body.pilot and (
                    state != "allowed"
                    or not consent
                    or not await actor.personas.permitted(user, role)
                ):
                    raise HTTPException(422, "用户需要已批准、同意且可访问该人格")
                await target_store.set_conversation_pilot(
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
        elif body.action == "restart_adapter":
            ok = bool(body.channel and directory.route(body.channel).restart_adapter(body.channel))
        elif body.action == "cancel":
            if directory.isolated and not body.channel:
                raise HTTPException(422, "取消任务时需要指定渠道")
            ok = bool(
                await target_store._write(
                    "UPDATE inbound_tasks SET phase='cancelled',payload=NULL,updated=? "
                    "WHERE id=? AND phase='received' AND (? IS NULL OR channel=?)",
                    (int(time.time()), body.task, body.channel, body.channel),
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
            outcome = await (actor if user else bot).personas.admin_command(command)
            ok = outcome.startswith(("权限已更新", "人格配置已重新加载")) or outcome.endswith(
                ("已启用。", "已禁用。")
            )
        audit = target_store if user or body.action in {"cancel", "restart_adapter"} else store
        await audit._write(
            "INSERT INTO admin_audit (action,target,ok,created) VALUES (?,?,?,?)",
            (
                body.action,
                body.user or body.persona or body.task or body.channel,
                int(ok),
                int(time.time()),
            ),
        )
        if not ok:
            raise HTTPException(422, "操作未生效，请核对用户或人格配置")
        return {"ok": True}

    @route.get("/usage", dependencies=[Depends(session)])
    async def usage(days: Literal["1", "7", "30"] = "1"):
        span = f"-{int(days) - 1} days"
        if directory.isolated:
            all_channels, users, personas = [], [], []
            recorded = [0, 0]
            for name, item in scopes:
                local = item.bot.store
                model = (
                    await local._rows(
                        "SELECT coalesce(sum(requests),0),coalesce(sum(tokens),0),coalesce(sum(cost),0) "
                        "FROM model_daily WHERE scope='global' AND day>=date('now','+8 hours',?)",
                        (span,),
                    )
                )[0]
                network = (
                    await local._rows(
                        "SELECT coalesce(sum(attempts),0),coalesce(sum(cost),0) FROM network_daily "
                        "WHERE scope='global' AND day>=date('now','+8 hours',?)",
                        (span,),
                    )
                )[0]
                amounts = await local._rows(
                    """SELECT persona,count(*),coalesce(sum(input),0),coalesce(sum(output),0),
                              coalesce(sum(estimated),0),
                              coalesce(sum(CASE WHEN estimated IS NULL THEN reserved END),0)
                       FROM d13_model_meter WHERE day>=date('now','+8 hours',?) GROUP BY persona""",
                    (span,),
                )
                all_channels.append(
                    dict(
                        channel=name,
                        requests=model[0],
                        tokens=model[1],
                        model_micros=model[2],
                        web_requests=network[0],
                        web_micros=network[1],
                        settled_estimated_micros=sum(row[4] for row in amounts),
                        reserved_micros=sum(row[5] for row in amounts),
                        historical_unclassified_micros=max(
                            0, model[2] - sum(row[4] + row[5] for row in amounts)
                        ),
                        billed_micros=None,
                    )
                )
                personas.extend(
                    dict(
                        channel=name,
                        persona=p,
                        requests=n,
                        input=i,
                        output=o,
                        estimated_micros=e,
                        reserved_micros=r,
                    )
                    for p, n, i, o, e, r in amounts
                )
                for index, value in enumerate(
                    (
                        await local._rows(
                            "SELECT coalesce(sum(input),0),coalesce(sum(output),0) FROM usage"
                        )
                    )[0]
                ):
                    recorded[index] += value
                for user, n, t, m, r in await local._rows(
                    """WITH spending AS (
                         SELECT scope,day,requests,tokens,cost AS model,0 AS web FROM model_daily WHERE scope LIKE 'user:%'
                         UNION ALL
                         SELECT scope,day,0,0,0,cost FROM network_daily WHERE scope LIKE 'user:%'
                       )
                       SELECT u.id,sum(requests),sum(tokens),sum(model),sum(web)
                       FROM spending JOIN users u ON scope='user:'||u.id
                       WHERE u.consent=1 AND day>=date('now','+8 hours',?)
                       GROUP BY u.id ORDER BY sum(model)+sum(web) DESC,u.id LIMIT 50""",
                    (span,),
                ):
                    users.append(
                        dict(
                            id=alias(user, name),
                            channel=name,
                            requests=n,
                            tokens=t,
                            model_micros=m,
                            web_micros=r,
                        )
                    )
            return dict(
                days=int(days),
                requests=sum(c["requests"] for c in all_channels),
                tokens=sum(c["tokens"] for c in all_channels),
                micros=sum(c["model_micros"] for c in all_channels),
                network_requests=sum(c["web_requests"] for c in all_channels),
                network_micros=sum(c["web_micros"] for c in all_channels),
                billed_micros=None,
                recorded_tokens={"input": recorded[0], "output": recorded[1]},
                users=users,
                personas=personas,
                channels=all_channels,
            )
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
        rows = []
        for name, item in scopes:
            rows.extend(
                (a, t, o, c, name)
                for a, t, o, c in await item.bot.store._rows(
                    "SELECT action,target,ok,created FROM admin_audit ORDER BY id DESC LIMIT 100"
                )
            )
        return [
            dict(
                action=a,
                target=t,
                ok=bool(o),
                created=c,
                channel=name if a != "legacy_key_login" else None,
            )
            for a, t, o, c, name in sorted(
                rows, key=lambda row: (-row[3], row[0] == "legacy_key_login")
            )[:100]
        ]

    app.include_router(route)
    if dist and (dist / "index.html").is_file() and (dist / "assets").is_dir():
        app.mount("/admin/assets", StaticFiles(directory=dist / "assets"), name="admin-assets")

        @app.get("/admin/")
        async def web():
            return FileResponse(dist / "index.html", headers={"Cache-Control": "no-store"})
