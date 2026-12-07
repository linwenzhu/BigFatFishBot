"""Ephemeral iLink contexts owned by one live credential and adapter account."""

import asyncio
from contextvars import ContextVar
from dataclasses import dataclass, field
from time import time
from uuid import uuid4

from openilink.errors import APIError

from ..store import fingerprint
from ..unified.channel import DailySendWaiting

PROACTIVE = ContextVar("ilink_proactive_send", default=False)
CONTEXT_AGE = 6 * 3600
SEND_INTERVAL = 10


@dataclass
class Context:
    stamp: int
    key: str
    peer: str = field(repr=False)
    token: str = field(repr=False)
    witness: str = field(default_factory=lambda: uuid4().hex)


class ContextCache:
    def __init__(self, account, peer, *, clock=time, max_age=CONTEXT_AGE):
        self.account, self.peer, self.clock = account, peer, clock
        self.max_age = min(CONTEXT_AGE, max_age)
        self.values = {}
        self.watermarks = {}
        self.send_lock = asyncio.Lock()
        self.last_send = float("-inf")
        self.reply_waiters = 0
        self.online = False

    def fresh(self):
        minimum = self.clock() - self.max_age
        self.values = {
            scope: item for scope, item in self.values.items() if item.stamp / 1000 > minimum
        }
        self.watermarks = {
            scope: entry for scope, entry in self.watermarks.items() if entry[0] / 1000 > minimum
        }
        return {scope: entry.witness for scope, entry in self.values.items()}

    def observe(self, raw, message):
        self.fresh()
        now = self.clock()
        stamp = raw.create_time_ms
        peer = message.sender
        scope = message.user
        old = self.watermarks.get(scope)
        if (
            message.account != self.account
            or (self.peer and peer != self.peer)
            or (raw.to_user_id and raw.to_user_id != self.account)
            or not now - self.max_age < stamp / 1000 <= now + 30
            or (old and (stamp <= old[0] or message.message_id == old[1]))
            or (scope not in self.watermarks and len(self.watermarks) >= 64)
        ):
            return
        self.watermarks[scope] = (stamp, message.message_id)
        self.values[scope] = Context(stamp, message.message_id, peer, raw.context_token)

    def revoked(self, supplied, approved):
        for scope in supplied.keys() - approved.keys():
            entry = self.values.get(scope)
            if entry and entry.witness == supplied[scope]:
                self.values.pop(scope)

    async def reply(self, client, peer, text, token):
        self.reply_waiters += 1
        try:
            async with self.send_lock:
                self.last_send = self.clock()
                return await asyncio.to_thread(client.send_text, peer, text, token)
        finally:
            self.reply_waiters -= 1

    async def proactive(self, client, peer, text, witness):
        # Do not queue background work in front of a regular reply.
        if self.reply_waiters or self.send_lock.locked():
            raise DailySendWaiting("waiting_cooldown", retry_after=1)
        async with self.send_lock:
            self.fresh()
            scope = fingerprint("ilink", self.account, peer)[:32]
            entry = self.values.get(scope)
            if not self.online or not entry or entry.peer != peer or entry.witness != witness:
                raise DailySendWaiting("waiting_context")
            cooldown = self.last_send + SEND_INTERVAL - self.clock()
            if cooldown > 0:
                raise DailySendWaiting("waiting_cooldown", retry_after=min(cooldown, SEND_INTERVAL))
            self.last_send = self.clock()
            active = PROACTIVE.set(True)
            try:
                await asyncio.to_thread(client.send_text, peer, text, entry.token)
            except APIError as error:
                if error.is_session_expired():
                    self.values.pop(scope, None)
                    raise DailySendWaiting("waiting_limit") from None
                raise
            finally:
                PROACTIVE.reset(active)
