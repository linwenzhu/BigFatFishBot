"""Adapter contract and HTTP bridge for channel processes."""

import asyncio
import logging
from typing import Protocol
from urllib.parse import urlsplit
from uuid import uuid4

import httpx

from ..messages import Message
from .service import AdapterReport, Channel, Inbound, Outcome, Receipt, ReplyTask, TaskView

log = logging.getLogger(__name__)


def require_loopback(value: str, scheme: str) -> str:
    url = urlsplit(value)
    if (
        url.scheme != scheme
        or not url.port
        or url.netloc not in {f"127.0.0.1:{url.port}", f"[::1]:{url.port}"}
        or url.query
        or url.fragment
        or any(character.isspace() for character in value)
        or "\\" in value
    ):
        raise ValueError(f"必须使用本机 {scheme} 地址及明确端口")
    return value


class ChannelAdapter(Protocol):
    async def submit(self, message: Message) -> asyncio.Future[bool]: ...


class SendRejected(Exception):
    """The protocol explicitly rejected the send."""

    outcome = "rejected"


class DailySendWaiting(Exception):
    def __init__(self, reason, *, retry_after=0):
        self.reason = reason
        self.retry_after = retry_after


class CoreUnavailable(ConnectionError):
    """The QQ event has not yet been durably admitted."""


class RemoteChannel:
    def __init__(
        self,
        client: httpx.AsyncClient,
        channel: Channel,
        *,
        capacity: int = 32,
        poll_seconds: float = 0.18,
        job_seconds: float = 240,
        release: str = "development",
    ) -> None:
        self.client = client
        self.channel = channel
        self.capacity = asyncio.Semaphore(capacity)
        self.poll_seconds = poll_seconds
        self.job_seconds = job_seconds
        self.workers: set[asyncio.Task[bool]] = set()
        self.jobs: dict[str, asyncio.Task[bool]] = {}
        self.connections: set[str] = set()
        self.connection_managed = False
        self.instance = uuid4().hex
        self.release = release
        self.bindings = 1 if channel == "qq" else 0
        self.error = ""
        self.restart_requested = asyncio.Event()

    def connection(self, ready: bool, scope: str = "gateway") -> None:
        self.connection_managed = True
        if ready:
            self.connections.add(scope)
        else:
            self.connections.discard(scope)

    async def heartbeat(self) -> None:
        while True:
            report = AdapterReport(
                instance=self.instance,
                version=self.release,
                accounts=len(self.connections),
                bindings=self.bindings,
                error=self.error,
            )
            try:
                response = await self.client.post(
                    "/v2/channel/heartbeat",
                    params={"online": bool(self.connections)},
                    json=report.model_dump(),
                )
                if (
                    response.status_code == 204
                    and response.headers.get("X-BFF-Adapter-Restart") == "1"
                ):
                    self.restart_requested.set()
            except httpx.TransportError:
                pass
            await asyncio.sleep(5)

    async def _retry(self, method: str, url: str, **options) -> httpx.Response:
        # Only idempotent operations use this transport retry.
        attempts = 4 if url == "/v2/messages" else 2
        for attempt in range(attempts):
            try:
                response = await self.client.request(method, url, **options)
            except httpx.TransportError:
                if attempt == attempts - 1:
                    raise
            else:
                if response.status_code != 503 or attempt == attempts - 1:
                    return response
            await asyncio.sleep(min(2.0, self.poll_seconds * 2**attempt))
        raise AssertionError("retry loop exhausted")

    async def submit(self, message: Message) -> asyncio.Future[bool]:
        if message.channel != self.channel:
            raise ValueError("channel scope mismatch")
        await self.capacity.acquire()
        try:
            payload = Inbound.model_validate(message.model_dump(exclude={"channel"}))
            response = await self._retry("POST", "/v2/messages", json=payload.model_dump())
            response.raise_for_status()
            view = TaskView.model_validate_json(response.content)
        except (httpx.HTTPError, ValueError) as error:
            self.capacity.release()
            log.warning("core_submission_failed", extra={"error_type": type(error).__name__})
            if self.channel == "qq" and (
                isinstance(error, httpx.TransportError)
                or (isinstance(error, httpx.HTTPStatusError) and error.response.status_code >= 500)
            ):
                self.error = "core_unavailable"
                raise CoreUnavailable from None
            failed = asyncio.get_running_loop().create_future()
            failed.set_result(False)
            return failed
        except BaseException:
            self.capacity.release()
            raise

        return self._track(view.id, message)

    def _track(self, identifier: str, message: Message) -> asyncio.Future[bool]:
        if (worker := self.jobs.get(identifier)) is not None:
            self.capacity.release()
            return worker
        task = asyncio.create_task(self._drive(identifier, message))
        self.workers.add(task)
        self.jobs[identifier] = task

        def finished(worker):
            self.workers.discard(worker)
            self.jobs.pop(identifier, None)
            self.capacity.release()

        task.add_done_callback(finished)
        return task

    async def restore_qq(self, account: int, send) -> None:
        while True:
            try:
                response = await self.client.get(
                    "/v2/channel/pending", params={"account": str(account)}
                )
                response.raise_for_status()
                for row in response.json():
                    identifier, sender = row["id"], row["sender"]
                    if identifier in self.jobs or not sender.isascii() or not sender.isdigit():
                        continue
                    if self.capacity.locked():
                        break
                    await self.capacity.acquire()

                    async def reply(text, index, target=int(sender)):
                        await send(target, text)

                    self._track(
                        identifier,
                        Message(
                            channel="qq",
                            account=str(account),
                            sender=sender,
                            message_id=identifier,
                            text="",
                            reply=reply,
                        ),
                    )
            except (httpx.HTTPError, ValueError, TypeError, KeyError):
                pass
            await asyncio.sleep(2)

    async def deliver_daily_qq(self, account: int, send) -> None:
        while True:
            try:
                await self._daily_qq(account, send)
            except (httpx.HTTPError, ValueError, TypeError, KeyError):
                pass
            await asyncio.sleep(2)

    async def _daily_qq(self, account, send):
        async def deliver(sender, text, _):
            await send(int(sender), text)

        await self.daily_delivery(str(account), {}, deliver)

    async def daily_delivery(self, account, peers, send):
        base = "/v2/channel/daily/"
        identity = {"account": account, "instance": self.instance, "peers": peers}
        claimed = await self.client.post(base + "claim", json=identity)
        if claimed.status_code in (204, 404):
            return
        claimed.raise_for_status()
        lease = claimed.json()
        if lease.get("kind") != "daily_writing":
            return
        identity.update(part=lease["id"], lease=lease["lease"])
        allowed = await self.client.post(base + "authorize", json=identity)
        if allowed.status_code in (204, 404):
            return
        allowed.raise_for_status()
        packet = allowed.json()
        retry_after = 0
        try:
            await send(packet["sender"], packet["text"], packet.get("context"))
        except DailySendWaiting as error:
            outcome = error.reason
            retry_after = error.retry_after
        except SendRejected:
            outcome = "rejected"
        except Exception:
            outcome = "unknown"
        else:
            outcome = "accepted"
        receipt = {**identity, "outcome": outcome}
        if outcome == "waiting_cooldown":
            receipt["retry_after"] = retry_after
        await self._retry("POST", base + "receipt", json=receipt)

    async def daily_contexts(self, account, peers):
        response = await self.client.post(
            "/v2/channel/daily/context",
            json={"account": account, "instance": self.instance, "peers": peers},
        )
        if response.status_code == 200:
            return response.json()
        return None

    async def _drive(self, job_id: str, message: Message) -> bool:
        path = f"/v2/tasks/{job_id}"
        try:
            async with asyncio.timeout(self.job_seconds):
                while True:
                    response = await self._retry("GET", path)
                    response.raise_for_status()
                    status = TaskView.model_validate_json(response.content)
                    if status.state != "pending":
                        if self.channel == "ilink" and status.state != "completed":
                            # The durable result is final, so a replay cannot improve the outcome.
                            log.warning("ilink_terminal_unaccepted")
                            return True
                        return status.state == "completed"
                    if status.needs_replay:
                        if not message.text:
                            # The Core retains the authorized envelope and owns replay.
                            await asyncio.sleep(self.poll_seconds)
                            continue
                        original = Inbound.model_validate(message.model_dump(exclude={"channel"}))
                        replay = await self._retry(
                            "POST", "/v2/messages", json=original.model_dump()
                        )
                        replay.raise_for_status()
                        if TaskView.model_validate_json(replay.content).id != job_id:
                            raise ValueError("core replay changed original task")
                    elif status.reply_ready and (not self.connection_managed or self.connections):
                        claim = await self.client.post(path + "/reply")
                        claim.raise_for_status()
                        if claim.status_code != 204:
                            reply = ReplyTask.model_validate_json(claim.content)
                            outcome = await self._send(message, reply)
                            if outcome == "unknown":
                                self.error = "delivery_unknown"
                            receipt = Receipt(reply_id=reply.id, outcome=outcome)
                            saved = await self._retry(
                                "POST", path + "/receipt", json=receipt.model_dump()
                            )
                            saved.raise_for_status()
                    await asyncio.sleep(self.poll_seconds)
        except (httpx.HTTPError, TimeoutError, ValueError) as error:
            log.warning("core_task_failed", extra={"error_type": type(error).__name__})
            return False

    @staticmethod
    async def _send(message: Message, task: ReplyTask) -> Outcome:
        try:
            await message.reply(task.text, task.index)
        except SendRejected:
            return "rejected"
        except Exception as error:
            log.warning("channel_send_unknown", extra={"error_type": type(error).__name__})
            return "unknown"
        return "accepted"

    async def close(self) -> None:
        if self.workers:
            _, pending = await asyncio.wait(tuple(self.workers), timeout=10)
            for task in pending:
                task.cancel()
            await asyncio.gather(*pending, return_exceptions=True)
