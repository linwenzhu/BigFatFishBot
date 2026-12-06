"""FastAPI boundary for the standalone V2 core."""

import asyncio
from contextlib import asynccontextmanager
from hmac import compare_digest
from pathlib import Path
from typing import Annotated

from fastapi import Depends, FastAPI, Header, HTTPException, Query, Response
from fastapi.exceptions import RequestValidationError
from fastapi.responses import JSONResponse

from ..daily_writing.delivery import Claim, Confirmation, Outbox, Part
from .admin import install_admin
from .directory import CoreDirectory
from .service import (
    AdapterReport,
    Busy,
    Channel,
    Conflict,
    CoreService,
    Inbound,
    Receipt,
    ReplyTask,
    Task,
    TaskView,
)


def create_app(
    service: CoreService | CoreDirectory,
    tokens: dict[Channel, str],
    *,
    admin_key: str = "",
    admin_dist: Path | None = None,
    admin_auth: Path | None = None,
) -> FastAPI:
    directory = service if isinstance(service, CoreDirectory) else CoreDirectory(service)
    if (
        not tokens
        or any(
            len(token) < 32 or not token.isascii() or not token.isalnum()
            for token in tokens.values()
        )
        or len(set(tokens.values())) != len(tokens)
        or (directory.isolated and tokens.keys() != directory.services.keys())
    ):
        raise ValueError("各渠道必须使用独立的至少 32 字符 ASCII 字母数字 Token")

    @asynccontextmanager
    async def lifespan(_app: FastAPI):
        async def clean():
            while True:
                await asyncio.sleep(10)
                await directory.prune()
                await directory.daily.maintain()
                for outbox in directory.daily.outboxes.values():
                    await outbox.maintain()

        maintenance = asyncio.create_task(clean())
        writing = asyncio.create_task(directory.daily.serve())
        try:
            yield
        finally:
            maintenance.cancel()
            writing.cancel()
            await asyncio.gather(maintenance, writing, return_exceptions=True)
            await directory.close()

    app = FastAPI(lifespan=lifespan, docs_url=None, redoc_url=None, openapi_url=None)

    @app.exception_handler(RequestValidationError)
    async def invalid_input(_request, _error):
        return JSONResponse({"detail": "invalid request"}, status_code=422)

    async def authenticate(authorization: Annotated[str | None, Header()] = None) -> Channel:
        prefix = "Bearer "
        if authorization and authorization.startswith(prefix):
            presented = authorization[len(prefix) :].encode()
            for channel, token in tokens.items():
                if compare_digest(presented, token.encode()):
                    return channel
        raise HTTPException(401, "invalid channel credential")

    async def lookup(job_id: str, channel: Annotated[Channel, Depends(authenticate)]) -> Task:
        job = await directory.route(channel).lookup(channel, job_id)
        if job is None:
            raise HTTPException(404, "task not found")
        return job

    @app.get("/health")
    async def health():
        if not directory.accepting:
            raise HTTPException(503, "draining")
        return {"status": "ready", "api": "v2"}

    @app.get("/v2/channel/health")
    async def channel_health(channel: Annotated[Channel, Depends(authenticate)]):
        status = directory.route(channel).channel_status(channel)[channel]
        return status if directory.isolated else {key: status[key] for key in ("online", "last")}

    @app.post("/v2/channel/heartbeat", status_code=204, response_class=Response)
    async def channel_heartbeat(
        online: bool,
        channel: Annotated[Channel, Depends(authenticate)],
        report: AdapterReport | None = None,
    ):
        restart = directory.route(channel).heartbeat(channel, online, report)
        return Response(status_code=204, headers={"X-BFF-Adapter-Restart": "1"} if restart else {})

    @app.post("/v2/messages", status_code=202)
    async def submit(
        inbound: Inbound, channel: Annotated[Channel, Depends(authenticate)]
    ) -> TaskView:
        try:
            return await directory.route(channel).submit(channel, inbound)
        except Busy:
            raise HTTPException(503, "queue full") from None
        except Conflict:
            raise HTTPException(409, "message key conflict") from None

    @app.get("/v2/channel/pending")
    async def pending(
        account: Annotated[str, Query(pattern=r"^[0-9]{1,20}$")],
        channel: Annotated[Channel, Depends(authenticate)],
    ):
        if channel != "qq":
            raise HTTPException(404, "not available")
        return await directory.route(channel).restore_qq(account)

    async def daily_outbox(channel: Annotated[Channel, Depends(authenticate)]):
        if channel == "ilink":
            _, config = await directory.daily.control.config()
            if "ilink" not in config.channels:
                raise HTTPException(404, "proactive delivery unavailable")
        return directory.daily.outboxes[channel]

    @app.post("/v2/channel/daily/context")
    async def daily_context(body: Claim, outbox: Annotated[Outbox, Depends(daily_outbox)]):
        result = await outbox.contexts(body)
        return result if result is not None else Response(status_code=204)

    @app.post("/v2/channel/daily/claim")
    async def daily_claim(body: Claim, outbox: Annotated[Outbox, Depends(daily_outbox)]):
        result = await outbox.claim(body)
        return result if result else Response(status_code=204)

    @app.post("/v2/channel/daily/authorize")
    async def daily_authorize(body: Part, outbox: Annotated[Outbox, Depends(daily_outbox)]):
        result = await outbox.authorize(body)
        return result if result else Response(status_code=204)

    @app.post("/v2/channel/daily/receipt", status_code=204, response_class=Response)
    async def daily_receipt(body: Confirmation, outbox: Annotated[Outbox, Depends(daily_outbox)]):
        if not await outbox.receipt(body):
            raise HTTPException(409, "article receipt conflict")

    @app.get("/v2/tasks/{job_id}")
    async def status(job: Annotated[Task, Depends(lookup)]) -> TaskView:
        return job.view()

    @app.post("/v2/tasks/{job_id}/reply", response_model=ReplyTask)
    async def claim(job: Annotated[Task, Depends(lookup)]):
        reply = await directory.route(job.channel).claim(job)
        return reply if reply else Response(status_code=204)

    @app.post("/v2/tasks/{job_id}/receipt", status_code=204, response_class=Response)
    async def receipt(confirmation: Receipt, job: Annotated[Task, Depends(lookup)]):
        try:
            await directory.route(job.channel).receipt(job, confirmation)
        except Conflict:
            raise HTTPException(409, "receipt conflict") from None

    auth_file = admin_auth
    if auth_file is None and admin_key:
        auth_file = directory.primary.bot.settings.data_dir / "admin-auth.json"
    if admin_key or auth_file is not None:
        if admin_key and (
            len(admin_key) < 40
            or not admin_key.isascii()
            or not admin_key.isalnum()
            or admin_key in tokens.values()
        ):
            raise ValueError("管理凭证必须使用独立的至少 40 字符 ASCII 字母数字")
        install_admin(app, directory, admin_key, admin_dist, auth_file)
    return app
