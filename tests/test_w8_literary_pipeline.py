import asyncio
import json
from contextlib import asynccontextmanager
from dataclasses import replace
from datetime import datetime
from zoneinfo import ZoneInfo

import pytest
from test_daily_writing_runtime import authorize, capture, message, run

from bigfatfish.daily_writing.contracts import Rejected
from bigfatfish.daily_writing.planning import (
    paused_plan,
    preflight,
    queue_manual,
    resume_generation,
)
from bigfatfish.daily_writing.storage import ROLE
from bigfatfish.model import Completion
from bigfatfish.store import fingerprint

EXTRACTED = {
    "anchors": [
        {
            "id": "anchor-a",
            "kind": "observed",
            "text": "两人交换了道具摆放意见",
            "sources": ["chat-0"],
        }
    ],
    "signals": [{"kind": "inferred", "text": "也许想活跃气氛", "sources": ["chat-1"]}],
    "openings": [{"text": "若临开场前位置换了会怎样", "anchors": ["anchor-a"]}],
}


class FakeExtractor:
    def __init__(self, writer):
        self.profile = replace(
            writer.profile,
            name="fixture-extract",
            key="separate-fingerprint",
            model_id="fixture-deepseek",
            endpoint="https://extract.example.invalid",
            output=1200,
        )
        self.calls = []
        self.hook = None
        self.payload = EXTRACTED
        self.prompt_tokens = 40

    @asynccontextmanager
    async def open(self):
        yield self.profile, self.complete

    async def complete(self, messages, authorize_request):
        if not await authorize_request():
            raise Rejected("authorization_changed")
        self.calls.append(messages)
        if self.hook:
            await self.hook()
        return Completion(
            json.dumps(self.payload, ensure_ascii=False),
            self.prompt_tokens,
            30,
            model_version=self.profile.model_id,
            finish_reason="stop",
        )


async def allow_processing(channel, user, purpose):
    response = await channel.command(user, f"processing {purpose}")
    assert "/daily-writing confirm-processing" in response
    command = response.split("/daily-writing ", 1)[1].removesuffix("。")
    assert "已确认" in await channel.command(user, command)


def today(clock):
    return datetime.fromtimestamp(clock(), ZoneInfo("Asia/Shanghai")).date()


async def seed_memory(
    channel, user, clock, *, category="shared_topic", text="两人讨论了排练用具的摆放"
):
    store = channel.bot.store
    task, received = (
        await store._rows(
            "SELECT message_key,created FROM inbound_tasks WHERE user_scope=? ORDER BY created LIMIT 1",
            (user.user,),
        )
    )[0]
    version = (await channel.permitted(user.user)).version
    async with store.transaction():
        await store.db.execute(
            """INSERT INTO conversation_events(id,user_id,persona_id,persona_version,created,origin_hash)
               VALUES ('fixture-event',?,?,?,?,?)""",
            (user.user, ROLE, version, received, fingerprint(task)),
        )
        await store.db.execute(
            """INSERT INTO memory_items(user_id,persona_id,persona_version,kind,content,digest,
               provenance,sources,created,expires) VALUES(?,?,?,'event',?,'fixture-digest',?,'["fixture-event"]',?,?)""",
            (user.user, ROLE, version, text, category, clock(), clock() + 86400),
        )
        await store.db.execute(
            """INSERT INTO memory_sources SELECT id,'fixture-event' FROM memory_items
               WHERE user_id=?""",
            (user.user,),
        )


@pytest.mark.parametrize("mode", ["chat", "memory", "literary"])
@pytest.mark.parametrize("kind", ["qq", "ilink"])
async def test_w8_mode_transport_and_author_packet(tmp_path, mode, kind):
    async with run(tmp_path) as (directory, daily, fake, clock):
        channel, user = daily.channels[kind], message(kind)
        daily.extractor = extractor = FakeExtractor(fake)
        await authorize(channel, user, auto=False)
        await capture(directory, channel, user, clock, count=12, tag="original-fixture-")
        clock.advance(seconds=1)
        if mode == "memory":
            await allow_processing(channel, user, "memory")
            await seed_memory(channel, user, clock)
        if mode == "literary":
            await allow_processing(channel, user, "extract")
            await allow_processing(channel, user, "literary")
        plan = await preflight(channel, user.user, today(clock), material_mode=mode)
        assert not plan["reason"], plan
        assert len(plan["stage_quotes"]) == (2 if mode == "literary" else 1)
        assert not extractor.calls and not fake.calls
        key = await queue_manual(channel, user.user, plan, "generate_only")
        await daily.tick()
        rows = await channel.bot.store._rows("SELECT status,reason FROM dw_jobs WHERE id=?", (key,))
        assert rows == [("generated", None)], rows
        wire = fake.calls[0][0][1]["content"]
        assert ("day_chat" in wire) == (mode == "chat")
        assert ("original-fixture-" in wire) == (mode == "chat")
        assert len(extractor.calls) == (mode == "literary")
        assert len(fake.calls) == 1
        if mode == "literary":
            assert "anchor-a" in wire and "chat-0" not in wire
            assert "original-fixture-" in extractor.calls[0][1]["content"]
            assert (await channel.bot.store._rows("SELECT count(*) FROM dw_literary_sources"))[0][
                0
            ] == 24
        metered = await daily.control.store._rows(
            "SELECT purpose,stage FROM dw_usage ORDER BY rowid"
        )
        assert metered == ([("extract", "settled")] if mode == "literary" else []) + [
            ("author", "settled")
        ]


@pytest.mark.parametrize(
    "fault", ["no_authorization", "one_slot", "withdrawal", "missing_usage", "bad_source"]
)
async def test_two_stage_fail_closed(tmp_path, fault):
    async with run(tmp_path) as (directory, daily, fake, clock):
        channel, user = daily.channels["qq"], message()
        daily.extractor = extractor = FakeExtractor(fake)
        await authorize(channel, user, auto=False)
        await capture(directory, channel, user, clock, tag="test-")
        clock.advance(seconds=1)
        await allow_processing(channel, user, "extract")
        if fault != "no_authorization":
            await allow_processing(channel, user, "literary")
        if fault == "one_slot":
            revision, settings = await daily.control.config()
            await daily.control.configure(
                revision, settings.model_copy(update={"daily_requests": 1})
            )
        plan = await preflight(channel, user.user, today(clock), material_mode="literary")
        if fault in {"no_authorization", "one_slot"}:
            assert plan["reason"] in {"author_processing_grant_required", "budget_denied"}
            assert not extractor.calls and not fake.calls
            return
        key = await queue_manual(channel, user.user, plan, "generate_only")
        if fault == "withdrawal":

            async def withdraw():
                await channel.command(user, "processing literary off")

            extractor.hook = withdraw
        elif fault == "missing_usage":
            extractor.prompt_tokens = 0
        else:
            extractor.payload = {
                "anchors": [
                    {
                        "id": "anchor-a",
                        "text": "证据不存在",
                        "kind": "observed",
                        "sources": ["chat-10"],
                    }
                ]
            }
        await daily.tick()
        await daily.tick()
        assert not fake.calls and len(extractor.calls) == 1
        raw = await channel.bot.store._rows("SELECT status,reason FROM dw_jobs WHERE id=?", (key,))
        assert raw[0][0] == ("unknown" if fault == "missing_usage" else "failed")
        assert not await channel.bot.store._rows("SELECT 1 FROM dw_literary_materials")
        assert not await channel.bot.store._rows("SELECT 1 FROM dw_once")
        assert await daily.control.store._rows(
            "SELECT stage FROM dw_usage WHERE purpose='author'"
        ) == [("released",)]


async def test_memory_without_archive_and_with_expired_or_verbatim_source(tmp_path):
    async with run(tmp_path) as (directory, daily, fake, clock):
        channel, user = daily.channels["qq"], message()
        await authorize(channel, user, auto=False)
        await capture(directory, channel, user, clock, count=12, tag="fixture-")
        clock.advance(seconds=1)
        await allow_processing(channel, user, "memory")

        async def precheck():
            return await preflight(channel, user.user, today(clock), material_mode="memory")

        assert (await precheck())["reason"] == "memory_unavailable"
        await seed_memory(
            channel, user, clock, category="observed_interaction", text="合成聊天 fixture-0"
        )
        plan = await precheck()
        assert plan["reason"] == "insufficient_memory" and plan["materials"]["verbatim_memory"] == 1
        await channel.bot.store._write(
            "UPDATE memory_items SET content='两人提到了候场台',provenance='shared_topic'"
        )
        assert not (await precheck())["reason"]
        await channel.bot.store._write("UPDATE conversation_events SET created=created+86400")
        assert (await precheck())["reason"] == "insufficient_memory"
        assert not fake.calls


async def test_cache_resume_and_invalidation(tmp_path, monkeypatch):
    async with run(tmp_path) as (directory, daily, fake, clock):
        channel, user = daily.channels["qq"], message()
        daily.extractor = extractor = FakeExtractor(fake)
        await authorize(channel, user, auto=False)
        await capture(directory, channel, user, clock)
        clock.advance(seconds=1)
        for purpose in ("extract", "literary"):
            await allow_processing(channel, user, purpose)
        plan = await preflight(channel, user.user, today(clock), material_mode="literary")
        key = await queue_manual(channel, user.user, plan, "generate_only")
        original = daily.stage_ledger.egress

        async def interrupt(store, job, window, stage, approved):
            if stage.quote.purpose == "author":
                raise asyncio.CancelledError
            return await original(store, job, window, stage, approved)

        monkeypatch.setattr(daily.stage_ledger, "egress", interrupt)
        with pytest.raises(asyncio.CancelledError):
            await daily.tick()
        assert len(extractor.calls) == 1 and not fake.calls
        store = channel.bot.store
        assert await store._rows("SELECT count(*) FROM dw_literary_materials") == [(1,)]
        await store._write(
            "UPDATE dw_jobs SET status='paused',reason='fixture-interruption' WHERE id=?", (key,)
        )
        ready = await paused_plan(channel, user.user, key)
        assert not ready["reason"] and ready["materials"]["cache"] == "ready"
        assert len(ready["stage_quotes"]) == 1
        await resume_generation(channel, user.user, ready)
        monkeypatch.setattr(daily.stage_ledger, "egress", original)
        await daily.tick()
        assert len(extractor.calls) == len(fake.calls) == 1
        assert await store._rows("SELECT status FROM dw_jobs WHERE id=?", (key,)) == [
            ("generated",)
        ]
        await channel.command(user, "processing extract off")
        assert not await store._rows("SELECT 1 FROM dw_literary_materials")
        assert not await store._rows("SELECT 1 FROM dw_literary_sources")
        assert await store._rows("SELECT count(*) FROM dw_articles") == [(1,)]
        assert not await store._rows("SELECT 1 FROM memory_items")
