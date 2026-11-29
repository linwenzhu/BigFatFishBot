import asyncio
import logging
from collections import deque
from collections.abc import Awaitable, Callable
from dataclasses import dataclass, field

from .messages import Message

log = logging.getLogger(__name__)


@dataclass
class Lane:
    queue: deque[tuple[Message, asyncio.Future[bool]]] = field(default_factory=deque)
    task: asyncio.Task[None] | None = None


class Dispatcher:
    def __init__(
        self, handle: Callable[[list[Message]], Awaitable[None]], capacity: int, window: float
    ) -> None:
        self.handle = handle
        self.capacity = asyncio.Semaphore(capacity)
        self.window = window
        self.lanes: dict[str, Lane] = {}

    async def submit(self, message: Message) -> asyncio.Future[bool]:
        await self.capacity.acquire()
        done = asyncio.get_running_loop().create_future()
        lane = self.lanes.setdefault(message.user, Lane())
        lane.queue.append((message, done))
        if lane.task is None:
            lane.task = asyncio.create_task(self._run(message.user, lane))
        return done

    async def _run(self, user: str, lane: Lane) -> None:
        try:
            while lane.queue:
                batch = [lane.queue.popleft()]
                handled = False
                try:
                    if not batch[0][0].text.lstrip().startswith("/"):
                        await asyncio.sleep(self.window)
                        while (
                            lane.queue
                            and len(batch) < 8
                            and not lane.queue[0][0].text.lstrip().startswith("/")
                        ):
                            batch.append(lane.queue.popleft())
                    await self.handle([message for message, _ in batch])
                    handled = True
                except Exception as error:
                    log.error("message_failed", extra={"error_type": type(error).__name__})
                finally:
                    for _, done in batch:
                        if not done.done():
                            done.set_result(handled)
                        self.capacity.release()
        finally:
            for _, done in lane.queue:
                done.cancel()
                self.capacity.release()
            self.lanes.pop(user, None)

    async def close(self, timeout: float) -> None:
        tasks = [lane.task for lane in self.lanes.values() if lane.task is not None]
        if tasks:
            _, pending = await asyncio.wait(tasks, timeout=timeout)
            for task in pending:
                task.cancel()
            await asyncio.gather(*tasks, return_exceptions=True)
