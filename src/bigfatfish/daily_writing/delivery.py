"""Private dual-channel article outbox. A lease is separate from permission to send."""

from typing import Annotated, Literal
from uuid import uuid4

from pydantic import BaseModel, ConfigDict, Field

from ..messages import split_text
from ..store import fingerprint
from .contracts import Rejected
from .skill import digest
from .storage import guard, row

Identifier = Annotated[str, Field(pattern=r"^[0-9a-f]{24,32}$")]


class Claim(BaseModel):
    model_config = ConfigDict(extra="forbid", hide_input_in_errors=True)
    account: str = Field(min_length=1, max_length=256, repr=False)
    instance: Identifier
    peers: dict[Identifier, Identifier] = Field(default_factory=dict, max_length=64, repr=False)


class Part(Claim):
    part: Identifier
    lease: Identifier


class Confirmation(Part):
    outcome: Literal[
        "accepted", "rejected", "unknown", "waiting_context", "waiting_limit", "waiting_cooldown"
    ]
    retry_after: float = Field(0, ge=0, le=10)


def parts(title, body, limit):
    # Leave room for the sequence marker. Only the first fragment carries the title.
    title = title.replace("\n", " ").replace("\t", " ")
    ceiling = limit - 24
    header = "【文学创作 · 含虚构】\n" + title + "\n\n"
    texts = split_text(header + body, ceiling, 100, preserve_capacity=True)
    return [f"[{index}/{len(texts)}] {text}" for index, text in enumerate(texts, 1)]


class Outbox:
    def __init__(self, runtime, kind="qq"):
        self.runtime, self.kind = runtime, kind
        self.service = runtime.directory.services.get(kind, runtime.directory.primary)
        self.channel = self.service.daily
        self.store = self.channel.bot.store
        self.supported = False

    def online(self, instance):
        report = self.service.adapter_reports.get(self.kind)
        return bool(
            report
            and report.instance == instance
            and self.service.channel_status(self.kind)[self.kind]["online"]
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
            and self.kind in config.channels
        ):
            return config
        return None

    async def permitted_article(self, scope, version):
        role = await self.channel.permitted(scope)
        return bool(role and type(version) is int and 0 < version <= role.version)

    async def enqueue(self, key, scope, config, intent):
        now = self.runtime.clock()
        if not (
            config.enabled
            and config.delivery
            and self.kind in config.channels
            and self.runtime.provider.approved
            and self.runtime.directory.accepting
        ):
            raise Rejected("delivery_disabled")
        role = await self.channel.permitted(scope)
        if not role:
            raise Rejected("authorization_changed")
        async with self.store.transaction():
            db = self.store.db
            saved = await row(
                db,
                """SELECT j.generation,j.consent,j.version,j.status,CASE WHEN s.model_policy=4 THEN s.manual_since END
                    FROM dw_articles a JOIN dw_jobs j ON j.id=a.id
                    JOIN dw_subscriptions s ON s.scope=j.scope
                    WHERE a.id=? AND j.scope=? AND a.expires>? AND s.channel=?
                    AND j.profile IS NOT NULL AND s.revision=j.consent
                    AND (j.provider_fingerprint IS NULL OR j.provider_fingerprint=s.profile_key)""",
                (key, scope, now, self.kind),
            )
            if not saved or not saved[4] or not (0 < saved[2] <= role.version):
                raise Rejected("manual_delivery_not_consented")
            if not await guard(db, scope, saved[0], saved[1]):
                raise Rejected("authorization_changed")
            if saved[3] == "delivered":
                return key
            if await row(
                db,
                """SELECT 1 FROM dw_parts WHERE article=?
                                AND outcome IN ('unknown','leased','sending')""",
                (key,),
            ):
                raise Rejected("delivery_pending_or_unknown")
            await db.execute(
                """UPDATE dw_jobs SET intent=?,delivery_until=?,status='generated',reason=NULL WHERE id=?""",
                (intent, now + config.delivery_hours * 3600, key),
            )
            await db.execute(
                """UPDATE dw_parts SET outcome='ready',retry_at=0
                   WHERE article=? AND outcome='cancelled' AND attempts<3""",
                (key,),
            )
        return key

    async def cancel(self, key, scope):
        now = self.runtime.clock()
        async with self.store.transaction():
            db = self.store.db
            exists = await row(db, "SELECT 1 FROM dw_jobs WHERE id=? AND scope=?", (key, scope))
            if not exists:
                return False
            await db.execute(
                "UPDATE dw_jobs SET delivery_until=?,updated=? WHERE id=?", (now, now, key)
            )
            await db.execute(
                """UPDATE dw_parts SET outcome='cancelled',lease=NULL,instance=NULL WHERE article=?
                   AND outcome IN ('ready','leased','rejected','waiting_context','waiting_limit','waiting_cooldown')""",
                (key,),
            )
            await self.summarize(db, key, now)
        return True

    async def fill(self, account, config, now):
        candidates = await self.store._rows(
            """SELECT a.id,a.title,a.body,j.scope,j.generation,j.consent,j.version
               FROM dw_articles a JOIN dw_jobs j ON a.id=j.id JOIN dw_subscriptions s ON s.scope=j.scope
               WHERE j.status='generated' AND s.channel=? AND s.account=?
               AND s.model_since IS NOT NULL AND s.model_policy=4 AND a.expires>? AND j.delivery_until>?
               AND ((j.intent='manual' AND s.manual_since IS NOT NULL)
                    OR (j.intent='auto' AND ? AND s.delivery=1 AND s.auto_due<=?))
               AND s.revision=j.consent AND j.profile IS NOT NULL
               AND (j.provider_fingerprint IS NULL OR j.provider_fingerprint=s.profile_key)
               ORDER BY j.end LIMIT 5""",
            (self.kind, account, now, now, config.auto_enabled, now),
        )
        for key, title, body, scope, generation, consent, version in candidates:
            if not await self.permitted_article(scope, version):
                continue
            fragments = parts(
                title,
                body,
                min(config.part_bytes, 900) if self.kind == "ilink" else config.part_bytes,
            )
            async with self.store.transaction():
                db = self.store.db
                if not await guard(db, scope, generation, consent):
                    continue
                cursor = await db.execute(
                    """UPDATE dw_jobs SET status='delivery_pending',updated=? WHERE id=? AND status='generated'
                       AND EXISTS(SELECT 1 FROM dw_subscriptions WHERE scope=? AND account=? AND (
                            (dw_jobs.intent='manual' AND manual_since IS NOT NULL)
                            OR (dw_jobs.intent='auto' AND ? AND delivery=1 AND auto_due<=?)))""",
                    (now, key, scope, account, config.auto_enabled, now),
                )
                if cursor.rowcount:
                    await db.executemany(
                        """INSERT OR IGNORE INTO dw_parts(id,article,position,body,hash,changed) VALUES(?,?,?,?,?,?)""",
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
            """SELECT p.id,p.article,p.position,j.scope,j.version,p.context_witness
               FROM dw_parts p JOIN dw_jobs j ON j.id=p.article JOIN dw_subscriptions s ON s.scope=j.scope
               WHERE s.channel=? AND s.account=? AND j.delivery_until>?
                 AND s.revision=j.consent AND j.profile IS NOT NULL
                 AND (j.provider_fingerprint IS NULL OR j.provider_fingerprint=s.profile_key)
                 AND ((j.intent='manual' AND s.manual_since IS NOT NULL)
                      OR (j.intent='auto' AND ? AND s.delivery=1 AND s.auto_due<=?))
                 AND p.outcome IN ('ready','rejected','waiting_context','waiting_limit','waiting_cooldown') AND p.attempts<3 AND p.retry_at<=?
                 AND NOT EXISTS(SELECT 1 FROM dw_parts prev WHERE prev.article=p.article
                                AND prev.position<p.position AND prev.outcome<>'accepted')
               ORDER BY j.end,p.position LIMIT 20""",
            (self.kind, request.account, now, config.auto_enabled, now, now),
        )
        for part, article, position, scope, version, previous_context in candidates:
            context = request.peers.get(scope) if self.kind == "ilink" else None
            if self.kind == "ilink" and not context:
                await self.store._write(
                    "UPDATE dw_parts SET outcome='waiting_context' WHERE id=? AND outcome='ready'",
                    (part,),
                )
                await self.store._write(
                    """UPDATE dw_jobs SET status='waiting_context',reason='waiting_context'
                       WHERE id=? AND status='delivery_pending'""",
                    (article,),
                )
                continue
            if context and previous_context and previous_context == context:
                held = await self.store._rows("SELECT outcome FROM dw_parts WHERE id=?", (part,))
                if held and held[0][0] in {"waiting_limit", "waiting_context"}:
                    continue
            if not await self.permitted_article(scope, version):
                continue
            lease = uuid4().hex
            async with self.store.transaction():
                db = self.store.db
                match = await self.current(db, part, request.account, now, config)
                if not match:
                    continue
                changed = await db.execute(
                    """UPDATE dw_parts SET outcome='leased',changed=?,lease=?,instance=?,context_witness=?
                       WHERE id=? AND retry_at<=? AND attempts<3 AND outcome IN ('ready','rejected','waiting_context','waiting_limit','waiting_cooldown')
                       AND NOT EXISTS(SELECT 1 FROM dw_parts prev WHERE prev.article=dw_parts.article
                           AND prev.position<dw_parts.position AND prev.outcome<>'accepted')""",
                    (now, lease, request.instance, context, part, now),
                )
                if changed.rowcount:
                    return dict(
                        kind="daily_writing", id=part, article=article, index=position, lease=lease
                    )
        return None

    async def current(self, db, part, account, now, config):
        return await row(
            db,
            """SELECT j.id,j.scope,j.generation,j.consent,j.version,s.peer,p.body,p.hash
               FROM dw_parts p JOIN dw_jobs j ON j.id=p.article JOIN dw_articles a ON a.id=j.id
               JOIN dw_subscriptions s ON s.scope=j.scope AND s.revision=j.consent
               JOIN users u ON u.id=j.scope WHERE p.id=? AND s.channel=? AND s.account=?
               AND a.expires>? AND j.delivery_until>? AND s.model_since IS NOT NULL AND s.model_policy=4
               AND ((j.intent='manual' AND s.manual_since IS NOT NULL)
                    OR (j.intent='auto' AND ? AND s.delivery=1 AND s.auto_due<=?))
               AND u.state='allowed' AND u.consent=1 AND j.profile IS NOT NULL
               AND (j.provider_fingerprint IS NULL OR j.provider_fingerprint=s.profile_key)
               AND j.generation=coalesce((SELECT revision FROM data_generation WHERE user_id=s.scope),'')""",
            (part, self.kind, account, now, now, config.auto_enabled, now),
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
        if not found or not await self.permitted_article(*found[0]):
            return None
        async with self.store.transaction():
            db = self.store.db
            match = await self.current(db, request.part, request.account, now, config)
            if not match:
                return None
            key, scope, _, _, _, sender, body, expected = match
            if fingerprint(self.kind, request.account, sender)[:32] != scope:
                return None
            if self.kind == "qq":
                if (
                    not sender.isascii()
                    or not sender.isdecimal()
                    or not 1 <= int(sender) <= 10**20 - 1
                ):
                    return None
            elif not request.peers.get(scope):
                return None
            if expected != digest(body.encode()):
                return None
            cursor = await db.execute(
                """UPDATE dw_parts SET outcome='sending',attempts=attempts+1,changed=?
                   WHERE id=? AND outcome='leased' AND lease=? AND instance=? AND changed>? AND context_witness IS ?""",
                (
                    now,
                    request.part,
                    request.lease,
                    request.instance,
                    now - 30,
                    request.peers.get(scope) if self.kind == "ilink" else None,
                ),
            )
            if not cursor.rowcount:
                return None
            await db.execute(
                "UPDATE dw_jobs SET status='delivering',updated=? WHERE id=?", (now, key)
            )
            return dict(sender=sender, text=body, hash=expected, context=request.peers.get(scope))

    async def receipt(self, request):
        now = self.runtime.clock()
        async with self.store.transaction():
            db = self.store.db
            existing = await row(
                db,
                """SELECT p.outcome,p.article,p.attempts FROM dw_parts p JOIN dw_jobs j ON j.id=p.article
                       JOIN dw_subscriptions s ON s.scope=j.scope WHERE p.id=? AND p.lease=?
                       AND p.instance=? AND s.channel=? AND s.account=?""",
                (request.part, request.lease, request.instance, self.kind, request.account),
            )
            if not existing:
                return False
            state, key, attempts = existing
            if state == request.outcome:
                return True
            if state != "sending" or (
                self.kind != "ilink" and request.outcome.startswith("waiting_")
            ):
                return False
            no_send = request.outcome in {"waiting_cooldown", "waiting_context"}
            delay = (
                max(0.25, request.retry_after)
                if request.outcome == "waiting_cooldown"
                else 0
                if request.outcome == "waiting_context"
                else 15 * (2 ** (attempts - 1))
            )
            await db.execute(
                """UPDATE dw_parts SET outcome=?,changed=?,retry_at=?,attempts=attempts-?
                   WHERE id=? AND outcome='sending'""",
                (request.outcome, now, now + delay, int(no_send), request.part),
            )
            await self.summarize(db, key, now)
            return True

    @staticmethod
    async def summarize(db, key, now):
        (
            accepted,
            count,
            unknown,
            exhausted,
            cancelled,
            waiting_context,
            waiting_limit,
            cooling,
        ) = await row(
            db,
            """SELECT sum(outcome='accepted'),count(*),max(outcome='unknown'),
                      max(outcome='rejected' AND attempts>=3),max(outcome='cancelled'),
                      max(outcome='waiting_context'),max(outcome='waiting_limit'),max(outcome='waiting_cooldown')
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
            else "waiting_limit"
            if waiting_limit
            else "waiting_context"
            if waiting_context
            else "waiting_cooldown"
            if cooling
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
            else "waiting_limit"
            if waiting_limit
            else "waiting_context"
            if waiting_context
            else "waiting_cooldown"
            if cooling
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

    async def contexts(self, request):
        if self.kind != "ilink" or not self.online(request.instance):
            return None
        users = await self.store._rows(
            """SELECT s.scope,s.peer FROM dw_subscriptions s JOIN users u ON u.id=s.scope
               WHERE s.channel=? AND s.account=? AND (s.delivery=1 OR s.manual_since IS NOT NULL)
               AND s.model_since IS NOT NULL AND s.model_policy=4
               AND u.state='allowed' AND u.consent=1""",
            (self.kind, request.account),
        )
        return {
            scope: request.peers[scope]
            for scope, peer in users
            if scope in request.peers
            and fingerprint(self.kind, request.account, peer)[:32] == scope
            and await self.channel.permitted(scope)
        }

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
