"""Private QQ article outbox. A lease is separate from permission to send."""

from typing import Annotated, Literal
from uuid import uuid4

from pydantic import BaseModel, ConfigDict, Field

from ..messages import split_text
from .skill import digest
from .storage import guard, row

Identifier = Annotated[str, Field(pattern=r"^[0-9a-f]{24,32}$")]


class Claim(BaseModel):
    model_config = ConfigDict(extra="forbid", hide_input_in_errors=True)
    account: str = Field(pattern=r"^[1-9][0-9]{0,19}$")
    instance: Identifier


class Part(Claim):
    part: Identifier
    lease: Identifier


class Confirmation(Part):
    outcome: Literal["accepted", "rejected", "unknown"]


def parts(title, body, limit):
    # Leave room for the sequence marker. Only the first fragment carries the title.
    title = title.replace("\n", " ").replace("\t", " ")
    ceiling = limit - 24
    header = "【文学创作 · 含虚构】\n" + title + "\n\n"
    texts = split_text(header + body, ceiling, 100, preserve_capacity=True)
    return [f"[{index}/{len(texts)}] {text}" for index, text in enumerate(texts, 1)]


class Outbox:
    def __init__(self, runtime):
        self.runtime = runtime
        self.service = runtime.directory.services.get("qq", runtime.directory.primary)
        self.channel = self.service.daily
        self.store = self.channel.bot.store
        self.supported = False

    def online(self, instance):
        report = self.service.adapter_reports.get("qq")
        return bool(
            report
            and report.instance == instance
            and self.service.channel_status("qq")["qq"]["online"]
        )

    async def available(self, instance):
        self.supported = self.online(instance)
        _, config = await self.runtime.control.config()
        if (
            self.supported
            and self.runtime.directory.accepting
            and self.runtime.provider.approved
            and config.enabled
            and config.delivery
            and "qq" in config.channels
        ):
            return config
        return None

    async def fill(self, account, config, now):
        candidates = await self.store._rows(
            """SELECT a.id,a.title,a.body,j.scope,j.generation,j.consent,j.version
               FROM dw_articles a JOIN dw_jobs j ON a.id=j.id JOIN dw_subscriptions s ON s.scope=j.scope
               WHERE j.status='generated' AND s.channel='qq' AND s.account=? AND s.delivery=1
               AND s.delivery_since<=j.created AND s.model_since IS NOT NULL AND a.expires>?
               AND j.profile=? ORDER BY j.end LIMIT 5""",
            (account, now, config.profile),
        )
        for key, title, body, scope, generation, consent, version in candidates:
            if not await self.channel.permitted(scope, version):
                continue
            fragments = parts(title, body, config.part_bytes)
            async with self.store.transaction():
                db = self.store.db
                if not await guard(db, scope, generation, consent):
                    continue
                cursor = await db.execute(
                    """UPDATE dw_jobs SET status='delivery_pending',updated=? WHERE id=? AND status='generated'
                       AND EXISTS(SELECT 1 FROM dw_subscriptions WHERE scope=? AND account=? AND delivery=1
                                  AND delivery_since<=dw_jobs.created)""",
                    (now, key, scope, account),
                )
                if cursor.rowcount:
                    await db.executemany(
                        """INSERT INTO dw_parts(id,article,position,body,hash,changed) VALUES(?,?,?,?,?,?)""",
                        [
                            (
                                digest(f"{key}:{i}".encode())[:24],
                                key,
                                i,
                                text,
                                digest(text.encode()),
                                now,
                            )
                            for i, text in enumerate(fragments)
                        ],
                    )

    async def claim(self, request):
        config = await self.available(request.instance)
        if not config:
            return None
        now = self.runtime.clock()
        await self.fill(request.account, config, now)
        candidates = await self.store._rows(
            """SELECT p.id,p.article,p.position,j.scope,j.version
               FROM dw_parts p JOIN dw_jobs j ON j.id=p.article JOIN dw_subscriptions s ON s.scope=j.scope
               WHERE s.channel='qq' AND s.account=? AND s.delivery=1 AND j.profile=?
                 AND p.outcome IN ('ready','rejected') AND p.attempts<3 AND p.retry_at<=?
                 AND NOT EXISTS(SELECT 1 FROM dw_parts prev WHERE prev.article=p.article
                                AND prev.position<p.position AND prev.outcome<>'accepted')
               ORDER BY j.end,p.position LIMIT 20""",
            (request.account, config.profile, now),
        )
        for part, article, position, scope, version in candidates:
            if not await self.channel.permitted(scope, version):
                continue
            lease = uuid4().hex
            async with self.store.transaction():
                db = self.store.db
                match = await self.current(db, part, request.account, now, config.profile)
                if not match:
                    continue
                changed = await db.execute(
                    """UPDATE dw_parts SET outcome='leased',changed=?,lease=?,instance=?
                       WHERE id=? AND retry_at<=? AND attempts<3 AND outcome IN ('ready','rejected')
                       AND NOT EXISTS(SELECT 1 FROM dw_parts prev WHERE prev.article=dw_parts.article
                           AND prev.position<dw_parts.position AND prev.outcome<>'accepted')""",
                    (now, lease, request.instance, part, now),
                )
                if changed.rowcount:
                    return dict(
                        kind="daily_writing", id=part, article=article, index=position, lease=lease
                    )
        return None

    @staticmethod
    async def current(db, part, account, now, profile):
        return await row(
            db,
            """SELECT j.id,j.scope,j.generation,j.consent,j.version,s.peer,p.body,p.hash
               FROM dw_parts p JOIN dw_jobs j ON j.id=p.article JOIN dw_articles a ON a.id=j.id
               JOIN dw_subscriptions s ON s.scope=j.scope AND s.revision=j.consent
               JOIN users u ON u.id=j.scope WHERE p.id=? AND s.channel='qq' AND s.account=?
               AND a.expires>? AND s.delivery=1 AND s.delivery_since<=j.created AND s.model_since IS NOT NULL
               AND u.state='allowed' AND u.consent=1 AND j.profile=?
               AND j.generation=coalesce((SELECT revision FROM data_generation WHERE user_id=s.scope),'')""",
            (part, account, now, profile),
        )

    async def authorize(self, request):
        config = await self.available(request.instance)
        if not config:
            return None
        now = self.runtime.clock()
        found = await self.store._rows(
            "SELECT j.scope,j.version FROM dw_parts p JOIN dw_jobs j ON j.id=p.article WHERE p.id=?",
            (request.part,),
        )
        if not found or not await self.channel.permitted(*found[0]):
            return None
        async with self.store.transaction():
            db = self.store.db
            match = await self.current(db, request.part, request.account, now, config.profile)
            if not match:
                return None
            key, _, _, _, _, sender, body, expected = match
            if not sender.isascii() or not sender.isdecimal() or not 1 <= int(sender) <= 10**20 - 1:
                return None
            if expected != digest(body.encode()):
                return None
            cursor = await db.execute(
                """UPDATE dw_parts SET outcome='sending',attempts=attempts+1,changed=?
                   WHERE id=? AND outcome='leased' AND lease=? AND instance=? AND changed>?""",
                (now, request.part, request.lease, request.instance, now - 30),
            )
            if not cursor.rowcount:
                return None
            await db.execute(
                "UPDATE dw_jobs SET status='delivering',updated=? WHERE id=?", (now, key)
            )
            return dict(sender=sender, text=body, hash=expected)

    async def receipt(self, request):
        now = self.runtime.clock()
        async with self.store.transaction():
            db = self.store.db
            existing = await row(
                db,
                """SELECT p.outcome,p.article,p.attempts FROM dw_parts p JOIN dw_jobs j ON j.id=p.article
                       JOIN dw_subscriptions s ON s.scope=j.scope WHERE p.id=? AND p.lease=?
                       AND p.instance=? AND s.channel='qq' AND s.account=?""",
                (request.part, request.lease, request.instance, request.account),
            )
            if not existing:
                return False
            state, key, attempts = existing
            if state == request.outcome:
                return True
            if state != "sending":
                return False
            await db.execute(
                "UPDATE dw_parts SET outcome=?,changed=?,retry_at=? WHERE id=?",
                (request.outcome, now, now + 15 * (2 ** (attempts - 1)), request.part),
            )
            await self.summarize(db, key, now)
            return True

    @staticmethod
    async def summarize(db, key, now):
        accepted, count, unknown, exhausted, cancelled = await row(
            db,
            """SELECT sum(outcome='accepted'),count(*),max(outcome='unknown'),
                      max(outcome='rejected' AND attempts>=3),max(outcome='cancelled')
               FROM dw_parts WHERE article=?""",
            (key,),
        )
        if not count:
            return
        reason = (
            "delivery_unknown"
            if unknown
            else "delivery_rejected"
            if exhausted
            else "delivery_cancelled"
            if cancelled
            else None
        )
        status = (
            "delivered"
            if accepted == count
            else "partial"
            if accepted
            else "unknown"
            if unknown
            else "failed"
            if exhausted
            else "cancelled"
            if cancelled
            else "delivery_pending"
        )
        await db.execute(
            "UPDATE dw_jobs SET status=?,reason=?,updated=? WHERE id=?",
            (status, reason, now, key),
        )

    async def maintain(self):
        async with self.store.transaction():
            db = self.store.db
            async with db.execute(
                """SELECT DISTINCT p.article FROM dw_parts p JOIN dw_jobs j ON j.id=p.article
                   WHERE p.outcome IN ('unknown','cancelled') AND j.status IN ('delivering','delivery_pending','partial') AND j.reason IS NULL"""
            ) as cursor:
                keys = await cursor.fetchall()
            for (key,) in keys:
                await self.summarize(db, key, self.runtime.clock())

    async def retry(self, key, scope):
        now = self.runtime.clock()
        return bool(
            await self.store._write(
                """UPDATE dw_parts SET retry_at=? WHERE article=? AND outcome='rejected' AND attempts<3
               AND article IN (SELECT id FROM dw_jobs WHERE scope=?)
               AND NOT EXISTS(SELECT 1 FROM dw_parts p WHERE p.article=dw_parts.article
                 AND p.position<dw_parts.position AND p.outcome<>'accepted')""",
                (now, key, scope),
            )
        )
