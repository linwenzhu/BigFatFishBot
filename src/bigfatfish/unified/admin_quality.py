"""Web entry points for opted-in quality data."""

import hashlib
import time
from typing import Annotated, Literal

from fastapi import Depends, HTTPException, Query
from fastapi.responses import JSONResponse, Response
from pydantic import Field

from ..quality_platform import (
    RETENTION_NOTICE,
    TAGS,
    QualityFilter,
    audit,
    candidate,
    encode_export,
    inspect_turn,
    json_value,
    metadata,
    review_turn,
    select_rows,
    split_delivered,
    statistics,
    suggest,
)

PRIVATE = {"Cache-Control": "no-store"}


class QualityPage(QualityFilter):
    offset: int = Field(0, ge=0, le=100_000)


class AdminQuality:
    def __init__(self, directory, alias):
        self.directory = directory
        self.alias = alias
        self.scopes = tuple(
            (name if directory.isolated else None, item)
            for name, item in directory.services.items()
        )

    async def scoped_turn(self, channel, event):
        store = self.directory.route(channel).bot.store
        row = await inspect_turn(store, event)
        if row is None:
            raise HTTPException(404, "语料已过期、撤回或不在此渠道")
        if not self.directory.isolated:
            recorded = json_value(row[7], {}).get("channel", "unknown")
            if recorded != "unknown" and recorded != channel:
                raise HTTPException(404, "语料不在此渠道")
        return store, row

    async def operation(self, body):
        if body.action == "quality_export":
            criteria = body.quality_filter or QualityFilter()
            if body.quality_raw and (not criteria.user or criteria.channel not in {"qq", "ilink"}):
                raise HTTPException(422, "正文导出需要同时指定渠道和一个脱敏用户")
            rows = await select_rows(self.scopes, self.alias, criteria, raw=body.quality_raw)
            maximum = 100 if body.quality_raw else 5000
            if len(rows) > maximum:
                raise HTTPException(422, "请缩小导出范围")
            payload, mime = encode_export(rows, body.quality_format)
            digest = hashlib.sha256(criteria.model_dump_json().encode()).hexdigest()[:16]
            store = self.directory.primary.bot.store
            await audit(
                store,
                body.action,
                f"{body.quality_format}:{len(rows)}:{digest}:{int(body.quality_raw)}",
            )
            return Response(
                payload,
                media_type=mime,
                headers=PRIVATE
                | {
                    "Content-Disposition": f"attachment; filename=quality-{int(time.time())}.{body.quality_format}",
                },
            )
        channel, event = body.channel, body.task
        if not channel or not event:
            raise HTTPException(422, "需要指定渠道与语料编号")
        store, row = await self.scoped_turn(channel, event)
        try:
            if body.action == "quality_review":
                success = body.quality_review and await review_turn(
                    store, event, row[2], body.quality_review
                )
                result = {"ok": bool(success)}
            else:
                identifier = (
                    await candidate(store, event, body.candidate_kind, json_value(row[10], []))
                    if body.candidate_kind
                    else None
                )
                success = bool(identifier)
                result = {"ok": success, "candidate": identifier}
        except ValueError:
            success = False
        await audit(store, body.action, channel, ok=bool(success))
        if not success:
            raise HTTPException(422, "语料失效、标签无效或仍待审核")
        return JSONResponse(result, headers=PRIVATE)

    def install(self, route, session):
        @route.get("/quality", dependencies=[Depends(session)])
        async def overview():
            rows = await select_rows(self.scopes, self.alias, QualityFilter())
            enabled = 0
            for _, item in self.scopes:
                enabled += (
                    await item.bot.store._rows(
                        "SELECT count(*) FROM quality_permission JOIN users ON id=user_id WHERE consent=1"
                    )
                )[0][0]
            return JSONResponse(
                statistics(rows, enabled) | {"tag_options": TAGS, "retention": RETENTION_NOTICE},
                headers=PRIVATE,
            )

        @route.get("/quality/turns", dependencies=[Depends(session)])
        async def turns(criteria: Annotated[QualityPage, Query()]):
            rows = await select_rows(self.scopes, self.alias, criteria)
            return JSONResponse(
                {"total": len(rows), "rows": rows[criteria.offset : criteria.offset + 50]},
                headers=PRIVATE,
            )

        @route.get("/quality/turns/{channel}/{event}", dependencies=[Depends(session)])
        async def detail(channel: Literal["qq", "ilink", "unknown"], event: str):
            if len(event) != 32 or any(c not in "0123456789abcdef" for c in event):
                raise HTTPException(404, "语料不存在")
            if channel == "unknown" and self.directory.isolated:
                raise HTTPException(404, "语料不在此渠道")
            store, row = await self.scoped_turn(channel, event)
            feedback = await store._rows(
                "SELECT kind,created,note FROM quality_feedback WHERE event_id=? ORDER BY created,rowid",
                (event,),
            )
            chosen = metadata(row, channel, self.alias)
            # Older records cannot supply historical fragment boundaries.
            fragments = split_delivered(row[14], json_value(row[8], [])) if row[8] else None
            candidates = await store._rows(
                "SELECT id,version,kind,guidance,created FROM quality_candidate WHERE event_id=? ORDER BY kind,version",
                (event,),
            )
            await audit(store, "quality_view", channel)
            return JSONResponse(
                chosen
                | {
                    "question": row[13],
                    "reply": row[14],
                    "confirmed_fragments": fragments,
                    "suggested_labels": suggest(row[14]),
                    "review_note": row[11] or "",
                    "review_rewrite": row[12] or "",
                    "feedback": [
                        dict(kind=kind, created=created, note=note)
                        for kind, created, note in feedback
                    ],
                    "candidates": [
                        dict(id=i, version=v, kind=k, guidance=json_value(g, {}), created=c)
                        for i, v, k, g, c in candidates
                    ],
                },
                headers=PRIVATE,
            )
