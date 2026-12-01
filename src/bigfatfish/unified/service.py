"""Channel-independent reply lifecycle built on the existing Bot and Dispatcher."""

import asyncio
import time
from dataclasses import dataclass, field
from typing import Literal
from uuid import uuid4

from pydantic import BaseModel, ConfigDict, Field

from ..bot import Bot
from ..dispatcher import Dispatcher
from ..messages import Message
from ..model import ChatModel
from ..settings import Settings
from ..store import Store, fingerprint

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


class ReplyTask(BaseModel):
    id: str
    index: int
    text: str


class Receipt(BaseModel):
    model_config = ConfigDict(extra="forbid")
    reply_id: str = Field(min_length=32, max_length=32)
    outcome: Outcome


@dataclass
class Delivery:
    reply: ReplyTask
    done: asyncio.Future[Outcome]
    claimed: bool = False


@dataclass
class Task:
    id: str
    channel: Channel
    key: str
    payload_digest: str
    state: State = "pending"
    finished_at: float | None = None
    delivery: Delivery | None = None
    receipts: dict[str, Outcome] = field(default_factory=dict)
    delivery_failed: bool = False

    def view(self) -> TaskView:
        return TaskView(
            id=self.id,
            state=self.state,
            reply_ready=self.delivery is not None and not self.delivery.claimed,
        )


class Busy(Exception):
    pass


class Conflict(Exception):
    pass


class DeliveryFailed(Exception):
    pass


class CoreService:
    def __init__(
        self,
        settings: Settings,
        store: Store,
        model: ChatModel,
        *,
        receipt_seconds: float = 45,
        retention_seconds: float = 300,
    ) -> None:
        self.bot = Bot(settings, store, model)
        self.dispatcher = Dispatcher(self.bot.handle, settings.queue_size, settings.merge_seconds)
        self.receipt_seconds = receipt_seconds
        self.retention_seconds = retention_seconds
        self.capacity = settings.queue_size
        self.jobs: dict[str, Task] = {}
        self.keys: dict[str, Task] = {}
        self.workers: set[asyncio.Task] = set()
        self.active = 0
        self.accepting = True

    def prune(self) -> None:
        cutoff = time.monotonic() - self.retention_seconds
        for job in tuple(self.jobs.values()):
            if job.finished_at is not None and job.finished_at <= cutoff:
                self.jobs.pop(job.id)
                self.keys.pop(job.key)

    async def submit(self, channel: Channel, incoming: Inbound) -> TaskView:
        self.prune()
        key = fingerprint(channel, incoming.account, incoming.sender, incoming.message_id)
        digest = fingerprint(incoming.model_dump_json())
        if (existing := self.keys.get(key)) is not None:
            if existing.payload_digest != digest:
                raise Conflict
            return existing.view()
        if (
            not self.accepting
            or self.active >= self.capacity
            or len(self.jobs) >= self.capacity * 8
        ):
            raise Busy
        job = Task(uuid4().hex, channel, key, digest)
        self.jobs[job.id] = self.keys[key] = job
        self.active += 1

        async def reply(text: str, index: int) -> None:
            result = asyncio.get_running_loop().create_future()
            job.delivery = Delivery(ReplyTask(id=uuid4().hex, index=index, text=text), result)
            try:
                if await asyncio.wait_for(result, timeout=self.receipt_seconds) != "accepted":
                    raise DeliveryFailed
            except (DeliveryFailed, TimeoutError):
                job.delivery_failed = True
                raise
            finally:
                job.delivery = None

        try:
            done = await self.dispatcher.submit(
                Message(channel=channel, reply=reply, **incoming.model_dump())
            )
        except BaseException:
            self.jobs.pop(job.id)
            self.keys.pop(key)
            self.active -= 1
            raise
        worker = asyncio.create_task(self._finish(job, done))
        self.workers.add(worker)
        worker.add_done_callback(self.workers.discard)
        return job.view()

    async def _finish(self, job: Task, done: asyncio.Future[bool]) -> None:
        try:
            job.state = "completed" if await done and not job.delivery_failed else "failed"
        except asyncio.CancelledError:
            job.state = "failed"
            raise
        finally:
            job.finished_at = time.monotonic()
            self.active -= 1

    def lookup(self, channel: Channel, job_id: str) -> Task | None:
        self.prune()
        job = self.jobs.get(job_id)
        return job if job and job.channel == channel else None

    def claim(self, job: Task) -> ReplyTask | None:
        delivery = job.delivery
        if delivery is None or delivery.claimed or delivery.done.done():
            return None
        delivery.claimed = True
        return delivery.reply

    def receipt(self, job: Task, receipt: Receipt) -> None:
        if receipt.reply_id in job.receipts:
            if job.receipts[receipt.reply_id] != receipt.outcome:
                raise Conflict
            return
        delivery = job.delivery
        if (
            delivery is None
            or not delivery.claimed
            or delivery.done.done()
            or delivery.reply.id != receipt.reply_id
        ):
            raise Conflict
        job.receipts[receipt.reply_id] = receipt.outcome
        delivery.done.set_result(receipt.outcome)

    async def close(self) -> None:
        self.accepting = False
        await self.dispatcher.close(timeout=8)
        await asyncio.gather(*self.workers, return_exceptions=True)
