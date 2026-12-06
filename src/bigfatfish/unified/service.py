"""Channel-independent reply lifecycle built on the existing Bot and Dispatcher."""

import asyncio
import logging
import sqlite3
import time
from collections import Counter
from dataclasses import dataclass, field
from typing import Literal

from pydantic import BaseModel, ConfigDict, Field

from ..bot import Bot
from ..budget import usage_persona
from ..conversation import EngineManager
from ..dispatcher import Dispatcher
from ..messages import TRUNCATION_NOTICE, Message
from ..model import ChatModel
from ..persona.config import DeliveryStyle
from ..persona.style import wait_for_bubble
from ..quality import Delivered, capture_fields
from ..settings import Settings
from ..store import Store, fingerprint
from .journal import Journal

log = logging.getLogger(__name__)

Channel = Literal["ilink", "qq"]
Outcome = Literal["accepted", "rejected", "unknown"]
State = Literal["pending", "completed", "failed"]


class Inbound(BaseModel):
    model_config = ConfigDict(extra="forbid")
    account: str = Field(min_length=1, max_length=256)
    sender: str = Field(min_length=1, max_length=256)
    message_id: str = Field(min_length=1, max_length=256)
    text: str = Field(min_length=1, max_length=30_000)
    chunk_bytes: int = Field(1800, ge=16, le=4096)
    max_parts: int = Field(8, ge=1, le=20)


class TaskView(BaseModel):
    id: str
    state: State
    reply_ready: bool
    phase: str
    batch_id: str | None = None
    needs_replay: bool = False


class ReplyTask(BaseModel):
    id: str
    index: int
    text: str


class Receipt(BaseModel):
    model_config = ConfigDict(extra="forbid")
    reply_id: str = Field(min_length=32, max_length=32)
    outcome: Outcome


class AdapterReport(BaseModel):
    model_config = ConfigDict(extra="forbid")
    instance: str = Field(pattern=r"^[a-f0-9]{32}$")
    version: str = Field(pattern=r"^(development|[a-f0-9]{7,40})$")
    accounts: int = Field(ge=0, le=1024)
    bindings: int = Field(ge=0, le=1024)
    error: Literal["", "network", "expired", "invalid", "core_unavailable", "delivery_unknown"] = ""


@dataclass
class Delivery:
    reply: ReplyTask
    done: asyncio.Future[Outcome]
    claimed: bool = False


@dataclass
class Task:
    id: str
    channel: Channel
    user: str
    generation: str
    phase: str
    batch_id: str | None = None
    persona_id: str | None = None
    delivery: Delivery | None = None
    outcomes: dict[int, Outcome] = field(default_factory=dict)
    started: float = field(default_factory=time.monotonic)
    part_lengths: list[int] = field(default_factory=list)
    first_ack_ms: int | None = None
    needs_replay: bool = False

    def view(self) -> TaskView:
        pending = self.phase in {"received", "processing"}
        return TaskView(
            id=self.id,
            state="pending" if pending else "completed" if self.phase == "completed" else "failed",
            phase=self.phase,
            batch_id=self.batch_id,
            needs_replay=self.needs_replay,
            reply_ready=self.delivery is not None and not self.delivery.claimed,
        )


class Busy(Exception):
    pass


class Conflict(Exception):
    pass


class DeliveryFailed(Exception):
    def __init__(self, outcome="rejected"):
        self.outcome = outcome


class CoreService:
    def __init__(
        self,
        settings: Settings,
        store: Store,
        model: ChatModel,
        *,
        receipt_seconds: float = 45,
        retention_seconds: float = 300,
        engines: EngineManager | None = None,
    ) -> None:
        self.daily = None
        self.bot = Bot(settings, store, model, durable=True, engines=engines)
        self.journal = Journal(store)
        self.dispatcher = Dispatcher(
            self._handle_batch, settings.queue_size, settings.merge_seconds
        )
        self.receipt_seconds = receipt_seconds
        self.capacity = settings.queue_size
        self.jobs: dict[str, Task] = {}
        self.inflight: dict[str, Task] = {}
        self.users: Counter[str] = Counter()
        self.channels: Counter[Channel] = Counter()
        self.workers: set[asyncio.Task] = set()
        self.gate = asyncio.Lock()
        self.accepting = True
        self.channel_heartbeats: dict[Channel, tuple[bool, int, int | None]] = {}
        self.adapter_reports: dict[Channel, AdapterReport] = {}
        self.pending_restart: dict[Channel, tuple[str, int]] = {}

    def heartbeat(
        self, channel: Channel, online: bool, report: AdapterReport | None = None
    ) -> bool:
        now = int(time.time())
        last = self.channel_heartbeats.get(channel, (False, 0, None))[2]
        self.channel_heartbeats[channel] = (online, now, now if online else last)
        if report is not None:
            self.adapter_reports[channel] = report
        pending = self.pending_restart.get(channel)
        return bool(report and pending and pending[0] == report.instance and pending[1] > now)

    def restart_adapter(self, channel: Channel) -> bool:
        report = self.adapter_reports.get(channel)
        _, timestamp, _ = self.channel_heartbeats.get(channel, (False, 0, None))
        now = int(time.time())
        if report is None or now - timestamp >= 16:
            return False
        previous = self.pending_restart.get(channel)
        if previous and previous[0] == report.instance and previous[1] > now:
            return False
        self.pending_restart[channel] = (report.instance, now + 60)
        return True

    def channel_status(self, channel: Channel | None = None) -> dict:
        now = int(time.time())
        heartbeats = self.channel_heartbeats
        if channel:
            heartbeats = {channel: heartbeats.get(channel, (False, 0, None))}
        return {
            channel: {
                "online": bool(details[0] and now - details[1] < 16),
                "last": details[2],
                "heartbeat": details[1] or None,
                "accounts": report.accounts
                if (report := self.adapter_reports.get(channel))
                and details[0]
                and now - details[1] < 16
                else 0,
                "bindings": report.bindings if report else None,
                "error": report.error if report else "",
                "version": report.version if report else None,
                "can_restart": report is not None and now - details[1] < 16,
            }
            for channel, details in heartbeats.items()
        }

    async def prune(self, *, maintain: bool = True) -> None:
        await self.journal.expire()
        if maintain:
            await self.bot.engines.maintain()

    @staticmethod
    def _view(row) -> Task:
        identifier, channel, user, _, _, generation, phase, batch, persona, _ = row
        return Task(identifier, channel, user, generation, phase, batch, persona)

    async def submit(self, channel: Channel, incoming: Inbound) -> TaskView:
        key = fingerprint(channel, incoming.account, incoming.sender, incoming.message_id)
        user = fingerprint(channel, incoming.account, incoming.sender)[:32]
        digest = fingerprint(incoming.model_dump_json())
        async with self.gate:
            row = await self.journal.by_key(key)
            if row is not None and row[3] != digest:
                log.warning("inbound_conflict", extra={"channel": channel})
                raise Conflict
            if row is not None and row[0] in self.jobs:
                return self.jobs[row[0]].view()
            if row is not None and row[6] not in {"received", "processing"}:
                return self._view(row).view()
            if (
                not self.accepting
                or len(self.jobs) >= self.capacity
                or self.channels[channel] >= max(1, (3 * self.capacity) // 4)
                or self.users[user] >= max(1, self.capacity // 4)
            ):
                raise Busy
            if row is None:
                route = (
                    (
                        incoming.account,
                        incoming.sender,
                        incoming.message_id,
                        incoming.chunk_bytes,
                        incoming.max_parts,
                    )
                    if channel == "qq"
                    else None
                )
                row = await self.journal.insert(
                    channel, user, key, digest, incoming.text, route=route
                )
            job = self._view(row)
            if job.phase == "completed":
                return job.view()
            if job.phase == "processing":
                parts = await self.journal.parts(job.batch_id or job.id)
                if parts:
                    await self._start_recovery(channel, job.batch_id or job.id, parts)
                    return (self.jobs.get(job.id) or job).view()
                if job.batch_id != job.id or incoming.text.lstrip().startswith("/"):
                    # Commands can have committed side effects with no reply. Do not repeat them.
                    await self.journal.finish(job.batch_id or job.id, "unknown")
                    current = await self.journal.by_id(channel, job.id)
                    return self._view(current).view()
                if row[9] >= 3:
                    await self.journal.finish(job.id, "failed")
                    return (await self.lookup(channel, job.id)).view()
                if row[4] is None or await self.bot.store.generation(user) != job.generation:
                    await self.journal.finish(job.id, "cancelled")
                    current = await self.journal.by_id(channel, job.id)
                    return self._view(current).view()
            await self._schedule(job, key, incoming)
            return job.view()

    async def restore_qq(self, account: str) -> list[dict]:
        pending = []
        for (
            identifier,
            sender,
            message_id,
            text,
            chunk_bytes,
            max_parts,
        ) in await self.journal.routable(account):
            original = Inbound(
                account=account,
                sender=sender,
                message_id=message_id,
                text=text,
                chunk_bytes=chunk_bytes,
                max_parts=max_parts,
            )
            try:
                task = await self.submit("qq", original)
            except Busy:
                break
            if task.id == identifier and task.state == "pending":
                pending.append({"id": identifier, "sender": sender})
        return pending

    async def _schedule(self, job: Task, key: str, incoming: Inbound) -> None:
        self.jobs[job.id] = self.inflight[key] = job
        self.users[job.user] += 1
        self.channels[job.channel] += 1

        async def prepare(chunks: list[str]) -> None:
            job.part_lengths = [len(chunk) for chunk in chunks]
            fields = incoming.text.strip().split()
            privacy_ack = fields == ["/forget"]
            grant_ack = (
                len(fields) == 4
                and fields[0] == "/persona-admin"
                and fields[1] in {"grant", "revoke"}
                and fields[3] == job.user
                and job.user in self.bot.settings.admin_ids
            )
            quality_ack = fields in (["/quality", "consent"], ["/quality", "withdraw"])
            model_ack = len(fields) == 3 and fields[:2] == ["/model", "withdraw"]
            if privacy_ack or grant_ack or quality_ack or model_ack:
                # Only these replies concern a change made by the command itself.
                job.generation = await self.bot.store.generation(job.user)
                await self.journal.refresh_control(job.id, job.generation, privacy_ack)
            await self.journal.stage(job.id, chunks)

        async def reply(content: str, index: int) -> None:
            parts = await self.journal.parts(job.id)
            if index >= len(parts) or parts[index][3] != "ready":
                job.outcomes[index] = "rejected"
                raise DeliveryFailed()
            await self._deliver(job, parts[index][0], index, content)

        async def persist(plan: dict) -> None:
            await self.journal.propose(job.id, plan)

        try:
            done = await self.dispatcher.submit(
                Message(
                    channel=job.channel,
                    reply=reply,
                    prepare=prepare,
                    commit_plan=persist,
                    **incoming.model_dump(),
                )
            )
        except BaseException:
            self._release(job, key)
            raise
        worker = asyncio.create_task(self._finish(job, key, done))
        self.workers.add(worker)
        worker.add_done_callback(self.workers.discard)

    async def _deliver(self, job: Task, identifier: str, index: int, content: str) -> None:
        result = asyncio.get_running_loop().create_future()
        job.delivery = Delivery(ReplyTask(id=identifier, index=index, text=content), result)
        try:
            outcome = await asyncio.wait_for(result, timeout=self.receipt_seconds)
            job.outcomes[index] = outcome
            if outcome != "accepted":
                raise DeliveryFailed(outcome)
            if job.first_ack_ms is None:
                job.first_ack_ms = round((time.monotonic() - job.started) * 1000)
        except (TimeoutError, asyncio.CancelledError):
            transitioned = await self.journal.transition(identifier, "sending", "unknown")
            job.outcomes[index] = "unknown" if transitioned else "rejected"
            raise
        finally:
            job.delivery = None

    async def _authorized(self, job: Task, *, current_selection: bool = True) -> bool:
        if await self.bot.store.generation(job.user) != job.generation:
            return False
        plan = await self.journal.proposal(job.id)
        if not plan:
            return True
        if current_selection:
            if "selection" in plan:
                if await self.bot.store.selected_persona(job.user) != plan["selection"]:
                    return False
            else:
                selected = self.bot.personas.registry.get(
                    await self.bot.store.selected_persona(job.user)
                )
                effective = (
                    selected.id
                    if selected and await self.bot.personas.permitted(job.user, selected)
                    else "default"
                )
                if effective != job.persona_id:
                    return False
        role = self.bot.personas.registry.get(job.persona_id)
        return bool(
            role
            and role.version == plan["version"]
            and await self.bot.chat_allowed(job.user, job.generation)
            and await self.bot.personas.permitted(job.user, role)
        )

    async def _commit_accepted(self, job: Task, parts) -> bool:
        plan = await self.journal.proposal(job.id)
        if not plan or not await self._authorized(job, current_selection=False):
            return False
        accepted = []
        for _, _, body, state in parts:
            if state != "accepted" or body is None:
                break
            accepted.append(body)
        if not accepted:
            return False
        args = plan["params"]
        truncated = accepted[-1].endswith(TRUNCATION_NOTICE)
        if len(accepted) != len(parts) or truncated:
            for key in ("director_updates", "plot_belief", "state_json", "note"):
                args.pop(key, None)
        states = [part[3] for part in parts[len(accepted) :]]
        state = (
            "partial_unknown"
            if set(states) & {"sending", "unknown"}
            else "partial_rejected"
            if "rejected" in states
            else "partial"
            if states or truncated
            else "accepted"
        )
        return await self.bot.store.record_chat(
            job.user,
            job.persona_id,
            plan["version"],
            plan["question"],
            "\n".join(accepted),
            plan["usage"],
            **capture_fields(plan.get("quality_draft"), Delivered(tuple(accepted), state)),
            **args,
        )

    async def _start_recovery(self, channel: Channel, identifier: str, parts) -> None:
        if identifier in self.jobs:
            return
        row = await self.journal.by_id(channel, identifier)
        if row is None or row[6] != "processing":
            return
        job = self._view(row)
        if len(self.jobs) >= self.capacity or self.users[job.user]:
            return
        self.jobs[identifier] = job
        self.users[job.user] += 1
        self.channels[job.channel] += 1
        worker = asyncio.create_task(self._recover(job, parts))
        self.workers.add(worker)
        worker.add_done_callback(self.workers.discard)

    async def _recover(self, job: Task, parts) -> None:
        try:
            phase = "completed"
            if all(body is not None for _, _, body, _ in parts):
                job.part_lengths = [len(body) for _, _, body, _ in parts]
            plan = await self.journal.proposal(job.id)
            pace = (
                DeliveryStyle.model_validate(plan["delivery"])
                if plan and "delivery" in plan
                else None
            )
            has_accepted = False
            for identifier, index, body, state in parts:
                if state in {"sending", "unknown"}:
                    phase = "unknown"
                    break
                if state == "accepted":
                    has_accepted = True
                    continue
                if state != "ready" or body is None:
                    phase = "failed" if await self._authorized(job) else "cancelled"
                    break
                if has_accepted and pace is not None:
                    await wait_for_bubble(pace)
                if not await self._authorized(job):
                    phase = "cancelled"
                    break
                try:
                    await self._deliver(job, identifier, index, body)
                    has_accepted = True
                except (DeliveryFailed, TimeoutError):
                    phase = "unknown" if job.outcomes.get(index) == "unknown" else "failed"
                    break
            received = await self.journal.parts(job.id)
            await self._commit_accepted(job, received)
            await self.journal.finish(job.id, phase)
            for _, index, _, outcome in received:
                if outcome in {"accepted", "rejected", "unknown"}:
                    job.outcomes[index] = outcome
                elif outcome == "sending":
                    job.outcomes[index] = "unknown"
            self._delivery_metrics(job, phase)
        except asyncio.CancelledError:
            raise
        except Exception as error:
            log.warning(
                "recovery_failed",
                extra={"channel": job.channel, "error_type": type(error).__name__},
            )
        finally:
            self._release(job, "")

    async def _handle_batch(self, batch: list[Message]) -> None:
        active = []
        for message in batch:
            job = self.inflight[message.dedup_key]
            row = await self.journal.by_id(job.channel, job.id)
            if row[6] not in {"received", "processing"}:
                continue
            if await self.bot.store.generation(job.user) != job.generation:
                await self.journal.finish(job.id, "cancelled")
            else:
                active.append((message, job))
        if not active:
            return
        role, _ = await self.bot.personas.resolve(active[-1][1].user)
        daily = await self.daily.capture_args(active[-1][0], role) if self.daily else None
        eligible = await self.journal.begin([job.id for _, job in active], role.id, daily=daily)
        selected = [(message, job) for message, job in active if job.id in eligible]
        if not selected:
            return
        batch, jobs = map(list, zip(*selected, strict=True))
        anchor = jobs[-1]
        for job in jobs:
            job.phase = "processing"
            job.batch_id = anchor.id
            job.persona_id = role.id
        content = batch[-1].text.lstrip()
        demands_chat = not content.startswith("/") or content.startswith("/search ")
        was_authorized = demands_chat and await self.bot.chat_allowed(
            anchor.user, anchor.generation
        )
        selection_at_start = await self.bot.store.selected_persona(anchor.user)
        try:
            token = usage_persona.set(role.id)
            for attempt in range(2):
                try:
                    await self.bot.handle(batch, claim=False)
                except (OSError, sqlite3.OperationalError):
                    if attempt or not was_authorized or await self.journal.parts(anchor.id):
                        raise
                    await asyncio.sleep(0.1)
                else:
                    break
        except asyncio.CancelledError:
            raise
        except Exception:
            if "accepted" in anchor.outcomes.values():
                # Keep the confirmed prefix and proposal available for retry.
                log.warning("post_delivery_commit_failed", extra={"channel": anchor.channel})
            else:
                await self.journal.finish(anchor.id, "failed")
            raise
        else:
            values = anchor.outcomes.values()
            state = (
                "unknown"
                if "unknown" in values
                else "failed"
                if "rejected" in values
                else "completed"
            )
            if (
                state == "completed"
                and was_authorized
                and (
                    not await self.bot.chat_allowed(anchor.user, anchor.generation)
                    or not await self.bot.personas.permitted(anchor.user, role)
                    or await self.bot.store.selected_persona(anchor.user) != selection_at_start
                )
            ):
                state = "cancelled"
            await self.journal.finish(anchor.id, state)
            self._delivery_metrics(anchor, state)
        finally:
            usage_persona.reset(token)

    @staticmethod
    def _delivery_metrics(job: Task, phase: str) -> None:
        lengths = job.part_lengths
        outcomes = Counter(job.outcomes.values())
        log.info(
            "reply_delivery",
            extra={
                "channel": job.channel,
                "persona_id": job.persona_id,
                "reply_chars": sum(lengths) if lengths else None,
                "reply_parts": len(lengths) if lengths else None,
                "part_chars": lengths,
                "first_ack_ms": job.first_ack_ms,
                "elapsed_ms": round((time.monotonic() - job.started) * 1000),
                "delivery_state": phase,
                "accepted_parts": outcomes["accepted"],
                "rejected_parts": outcomes["rejected"],
                "unknown_parts": outcomes["unknown"],
            },
        )

    def _release(self, job: Task, key: str) -> None:
        self.jobs.pop(job.id, None)
        self.inflight.pop(key, None)
        self.users[job.user] -= 1
        self.channels[job.channel] -= 1
        if self.users[job.user] == 0:
            del self.users[job.user]

    async def _finish(self, job: Task, key: str, done: asyncio.Future[bool]) -> None:
        try:
            await done
        finally:
            self._release(job, key)

    async def lookup(self, channel: Channel, identifier: str) -> Task | None:
        row = await self.journal.by_id(channel, identifier)
        if row is None:
            return None
        if identifier not in self.jobs and row[6] == "processing":
            async with self.gate:
                anchor = row[7] or identifier
                parts = await self.journal.parts(anchor)
                if parts:
                    await self._start_recovery(channel, anchor, parts)
        job = self.jobs.get(identifier) or self._view(row)
        if row[6] not in {"received", "processing"}:
            job.phase = row[6]
        elif identifier not in self.jobs and (row[7] or identifier) not in self.jobs:
            job.needs_replay = True
        return job

    async def claim(self, job: Task) -> ReplyTask | None:
        delivery = job.delivery
        if (
            job.phase != "processing"
            or delivery is None
            or delivery.claimed
            or delivery.done.done()
        ):
            return None
        # Set before awaiting so concurrent claim attempts cannot both expose the reply.
        delivery.claimed = True
        async with self.bot.personas.lock:
            if await self._authorized(job) and await self.journal.transition(
                delivery.reply.id,
                "ready",
                "sending",
                local_availability=self.bot.personas.controls is self.bot.store,
            ):
                return delivery.reply
        if not delivery.done.done():
            delivery.done.set_result("rejected")
        return None

    async def receipt(self, job: Task, receipt: Receipt) -> None:
        parts = await self.journal.parts(job.id)
        part = next((row for row in parts if row[0] == receipt.reply_id), None)
        if part is None:
            raise Conflict
        if part[3] == receipt.outcome:
            return
        daily = (
            await self.daily.receipt_args()
            if self.daily and receipt.outcome == "accepted"
            else None
        )
        if not await self.journal.transition(
            receipt.reply_id, "sending", receipt.outcome, daily=daily
        ):
            current = await self.journal.parts(job.id)
            if not any(row[0] == receipt.reply_id and row[3] == receipt.outcome for row in current):
                raise Conflict
        delivery = job.delivery
        if delivery and delivery.reply.id == receipt.reply_id and not delivery.done.done():
            delivery.done.set_result(receipt.outcome)

    async def close(self, *, close_engine: bool = True) -> None:
        self.accepting = False
        await self.dispatcher.close(timeout=8)
        if self.workers:
            _, pending = await asyncio.wait(tuple(self.workers), timeout=8)
            for task in pending:
                task.cancel()
            await asyncio.gather(*pending, return_exceptions=True)
        # Channel-owned AgentRuntime/Pi workers must close even when the
        # shared persona engine is closed once by CoreDirectory.
        await self.bot.agent.close()
        if close_engine:
            await self.bot.engines.close()
