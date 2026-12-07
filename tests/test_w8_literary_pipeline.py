import asyncio
import json
from contextlib import asynccontextmanager
from dataclasses import replace
from datetime import datetime
from pathlib import Path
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


async def capture_case(directory, channel, user, clock):
    path = Path(__file__).resolve().parents[1] / "research/dialogue_quality/w8/cases.json"
    turns = json.loads(path.read_text())["cases"][0]["turns"]
    await capture(directory, channel, user, clock, count=len(turns), tag="w8-case")
    store = channel.bot.store
    for side, index in (("user", 1), ("assistant", 2)):
        sources = await store._rows(
            "SELECT source FROM dw_material WHERE scope=? AND side=? ORDER BY stamp,source",
            (user.user, side),
        )
        for (source,), turn in zip(sources, turns, strict=True):
            await store._write(
                "UPDATE dw_material SET body=? WHERE source=?", (turn[index], source)
            )


@pytest.mark.parametrize("mode", ["chat", "memory", "literary"])
@pytest.mark.parametrize("kind", ["qq", "ilink"])
async def test_w8_mode_transport_and_author_packet(tmp_path, mode, kind):
    async with run(tmp_path) as (directory, daily, fake, clock):
        channel, user = daily.channels[kind], message(kind)
        daily.extractor = extractor = FakeExtractor(fake)
        await authorize(channel, user, auto=False)
        await capture_case(directory, channel, user, clock)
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
        assert ("彩排用的地标" in wire) == (mode == "chat")
        assert len(extractor.calls) == (mode == "literary")
        assert len(fake.calls) == 1
        if mode == "literary":
            assert "anchor-a" in wire and "chat-0" not in wire
            assert "彩排用的地标" in extractor.calls[0][1]["content"]
            assert (await channel.bot.store._rows("SELECT count(*) FROM dw_literary_sources"))[0][
                0
            ] == 12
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


async def test_both_channels_share_admission_and_reconciliation_is_idempotent(tmp_path):
    async with run(tmp_path) as (directory, daily, fake, clock):
        daily.extractor = extractor = FakeExtractor(fake)
        rev, configured = await daily.control.config()
        await daily.control.configure(rev, configured.model_copy(update={"daily_requests": 2}))
        jobs = []
        for kind in ("qq", "ilink"):
            channel, user = daily.channels[kind], message(kind)
            await authorize(channel, user, auto=False)
            await capture(directory, channel, user, clock, tag=kind)
            clock.advance(seconds=1)
            await allow_processing(channel, user, "literary")
            await allow_processing(channel, user, "extract")
            plan = await preflight(channel, user.user, today(clock), material_mode="literary")
            assert not plan["reason"]
            jobs.append(
                (channel, user, await queue_manual(channel, user.user, plan, "generate_only"))
            )
        await asyncio.gather(
            *(daily.resume_pending(channel, user.user) for channel, user, _ in jobs)
        )
        assert len(extractor.calls) == len(fake.calls) == 1
        assert {
            (await channel.bot.store._rows("SELECT status FROM dw_jobs WHERE id=?", (key,)))[0][0]
            for channel, _, key in jobs
        } == {"generated", "paused"}
        before = await daily.control.store._rows("SELECT stage,actual FROM dw_usage")
        clock.advance(seconds=300)
        await daily.stage_ledger.recover()
        assert await daily.control.store._rows("SELECT stage,actual FROM dw_usage") == before


async def test_local_settlement_is_reconciled_if_control_update_fails(tmp_path, monkeypatch):
    async with run(tmp_path) as (directory, daily, fake, clock):
        channel, user = daily.channels["ilink"], message("ilink")
        daily.extractor = extractor = FakeExtractor(fake)
        await authorize(channel, user, auto=False)
        await capture(directory, channel, user, clock)
        clock.advance(seconds=1)
        for use in ("extract", "literary"):
            await allow_processing(channel, user, use)
        plan = await preflight(channel, user.user, today(clock), material_mode="literary")
        key = await queue_manual(channel, user.user, plan, "generate_only")
        central = daily.control.store
        original = central._write

        async def interrupt(sql, args=()):
            if "UPDATE dw_usage SET stage=?, actual=?" in sql and args[0] == "settled":
                raise OSError("fixture")
            return await original(sql, args)

        monkeypatch.setattr(central, "_write", interrupt)
        await daily.tick()
        store = channel.bot.store
        assert await store._rows("SELECT status FROM dw_jobs WHERE id=?", (key,)) == [("failed",)]
        assert await store._rows("SELECT stage FROM dw_stage_attempts WHERE purpose='extract'") == [
            ("settled",)
        ]
        monkeypatch.setattr(central, "_write", original)
        clock.advance(seconds=300)
        totals = await store.model_budget_totals("2026-12-05")
        await daily.stage_ledger.recover()
        await daily.stage_ledger.recover()
        assert await store.model_budget_totals("2026-12-05") == (1, 70, 200)
        assert totals[0] == 2
        assert await central._rows("SELECT purpose,stage FROM dw_usage ORDER BY rowid") == [
            ("extract", "settled"),
            ("author", "released"),
        ]
        assert not await store._rows("SELECT 1 FROM dw_articles WHERE id=?", (key,))
        assert len(extractor.calls) == 1 and not fake.calls


async def test_extractor_http_has_one_guarded_post_and_no_retry(tmp_path, monkeypatch):
    import httpx

    from bigfatfish.daily_writing.literary import LiteraryMaterialExtractor
    from bigfatfish.model import ModelUnavailable

    calls = []

    def receive(request):
        calls.append(request)
        return httpx.Response(503)

    monkeypatch.setattr(httpx, "AsyncHTTPTransport", lambda **_: httpx.MockTransport(receive))
    async with run(tmp_path) as (_, _, fake, _):
        extractor = LiteraryMaterialExtractor(None)
        profile = FakeExtractor(fake).profile
        monkeypatch.setattr(extractor, "config", lambda: (profile, "fixture-key"))

        async def approve():
            return True

        async def deny():
            return False

        async with extractor.open() as (_, complete):
            with pytest.raises(Rejected, match="authorization_changed"):
                await complete([], deny)
            assert not calls
            with pytest.raises(ModelUnavailable, match="extractor_response_unavailable"):
                await complete([], approve)
            with pytest.raises(Rejected):
                await complete([], approve)
        assert len(calls) == 1
        assert calls[0].method == "POST"
        assert json.loads(calls[0].content)["thinking"] == {"type": "disabled"}


async def test_w8_additive_schema_and_w7_read_only_rollback(tmp_path):
    import os
    import subprocess
    import sys

    from bigfatfish.store import Store

    prior = os.environ.get("BFF_W7_SRC")
    if not prior:
        pytest.skip("set BFF_W7_SRC to the exact W7 source tree")
    path = tmp_path / "fixture.sqlite3"
    code = """
import asyncio,sys
from bigfatfish.store import Store
async def main():
    async with Store.open(sys.argv[1]) as store:
        if sys.argv[2] == "seed":
            await store.register("fixture")
            await store.set_state("fixture", "allowed")
            await store.consent("fixture")
            await store._write(
                "INSERT INTO dw_subscriptions(scope,channel,account,peer,persona,endpoint,profile_key,since,revision,timezone) VALUES('fixture','qq','bot','peer','shen_jianwei','fixture','fixture',1,'rev','UTC')"
            )
            await store._write(
                "INSERT INTO dw_jobs(id,scope,day,zone,start,end,generation,consent,version,status,created,updated) VALUES('job','fixture','2026-12-05','UTC',1,2,'','rev',1,'generated',3,3)"
            )
            await store._write("INSERT INTO dw_articles VALUES('job','title','fixture','mixed','fixture article',9999999999)")
        assert await store._rows("SELECT body FROM dw_articles") == [("fixture article",)]
        assert await store._rows("PRAGMA integrity_check") == [("ok",)]
        assert not await store._rows("PRAGMA foreign_key_check")
asyncio.run(main())
"""

    def old(stage):
        subprocess.run(
            [sys.executable, "-c", code, str(path), stage],
            cwd=tmp_path,
            env={"PYTHONPATH": prior},
            capture_output=True,
            text=True,
            check=True,
        )

    old("seed")
    async with Store.open(path) as store:
        assert await store._rows("SELECT material_mode,extraction_profile FROM dw_jobs") == [
            (None, None)
        ]
        await store._write(
            """INSERT INTO dw_usage(attempt,day,scope_key,reserved,blocked,currency,stage,purpose)
               VALUES('fixture-attempt','2026-12-05','opaque',10,1,'CNY','unknown','extract')"""
        )
    old("inspect")
    async with Store.open(path) as store:
        from bigfatfish.daily_writing.storage import DailyStore

        await DailyStore(store).maintain(datetime(2027, 2, 1, tzinfo=ZoneInfo("UTC")).timestamp())
        assert await store._rows("SELECT stage,purpose FROM dw_usage") == [("unknown", "extract")]
        assert await store._rows("SELECT body FROM dw_articles") == [("fixture article",)]


@pytest.mark.parametrize("mode", ["memory", "literary"])
async def test_kimi_and_mistral_get_the_same_derived_packet(tmp_path, mode):
    from test_daily_writing_runtime import FakeProvider

    from bigfatfish.daily_writing.mistral import MISTRAL_MODEL, MISTRAL_PROFILE

    async with run(tmp_path) as (directory, daily, kimi, clock):
        daily.extractor = FakeExtractor(kimi)
        mistral = FakeProvider()
        mistral.profile = replace(
            kimi.profile,
            name=MISTRAL_PROFILE,
            key="mistral-key",
            model_id=MISTRAL_MODEL,
            manual_only=True,
        )

        @asynccontextmanager
        async def select(config):
            fake = mistral if config.profile == MISTRAL_PROFILE else kimi
            yield fake.profile, fake

        kimi.open = select
        for kind, writer in (("qq", kimi), ("ilink", mistral)):
            channel, user = daily.channels[kind], message(kind)
            await authorize(channel, user, auto=False)
            await capture_case(directory, channel, user, clock)
            clock.advance(seconds=1)
            if writer is mistral:
                notice = await channel.command(user, "model mistral")
                code = notice.rsplit(" ", 1)[-1].removesuffix("。")
                assert "已同意" in await channel.command(user, f"confirm-model mistral {code}")
            notice = await channel.command(user, f"processing {mode} {writer.profile.name}")
            assert "/daily-writing confirm-processing" in notice
            assert "已确认" in await channel.command(
                user,
                notice.split("/daily-writing ", 1)[1].removesuffix("。"),
            )
            if mode == "memory":
                # Event IDs live in different databases, with the same public mapping.
                await seed_memory(channel, user, clock)
            else:
                await allow_processing(channel, user, "extract")
            plan = await preflight(
                channel,
                user.user,
                today(clock),
                material_mode=mode,
                model_profile=writer.profile.name,
            )
            assert not plan["reason"]
            await queue_manual(channel, user.user, plan, "generate_only")
        await daily.tick()
        assert len(kimi.calls) == len(mistral.calls) == 1
        assert kimi.calls[0][0][0] == mistral.calls[0][0][0]
        payloads = [
            json.loads(fake.calls[0][0][1]["content"].splitlines()[1]) for fake in (kimi, mistral)
        ]
        assert all("day_chat" not in p for p in payloads)
        for payload in payloads:
            payload["material"].pop("coverage", None)
        assert payloads[0]["material"] == payloads[1]["material"]
