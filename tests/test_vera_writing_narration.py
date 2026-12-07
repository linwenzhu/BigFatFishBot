import json
from datetime import datetime
from zoneinfo import ZoneInfo

import pytest
from test_daily_writing_runtime import authorize, capture, message, run

from bigfatfish.daily_writing.context import prepare
from bigfatfish.daily_writing.contracts import Fixture, Rejected
from bigfatfish.daily_writing.planning import preflight, queue_manual
from bigfatfish.daily_writing.skill import (
    NARRATION,
    NARRATION_VERSION,
    W5_VERSION,
    WRITING_VERSION,
    instructions,
)
from scripts.vera_daily_writer_w5 import MATERIAL


def test_narration_modes_share_material_and_keep_w5_replay():
    fixture = Fixture.model_validate_json(MATERIAL.read_bytes())
    prepared = {
        mode: prepare(fixture, "D", skill_version=NARRATION_VERSION, narration=mode)
        for mode in NARRATION
    }
    default = prepare(fixture, "D", skill_version=NARRATION_VERSION)
    assert default == prepared["third"]
    assert len({result.prompt_hash for result in prepared.values()}) == len(NARRATION)
    assert len({result.messages[1]["content"] for result in prepared.values()}) == 1
    for mode, result in prepared.items():
        prompt = result.messages[0]["content"]
        assert NARRATION[mode][1] in prompt
        rules = [
            "人物对白仍可使用",
            "明确确认的姓名",
            "不猜测性别",
            "原创对白",
        ]
        # 1.3 fiction-first intentionally replaces the 1.2 genre/replay wording.
        if NARRATION_VERSION == "1.3.0":
            rules += ["默认写短篇小说", "按题材选体裁", "从复述转向小说"]
        else:
            rules += ["体裁自由", "逐条复盘"]
        for rule in rules:
            assert rule in prompt
    legacy = instructions("D", version=W5_VERSION)
    assert "没有称呼或性别依据时，用「你」" in legacy
    assert "叙事偏好" not in legacy
    with pytest.raises(Rejected, match="invalid_narration"):
        prepare(fixture, "D", skill_version=NARRATION_VERSION, narration="fixture-invalid")


async def test_narration_setting_is_user_scoped_and_queued_snapshot_is_frozen(tmp_path):
    async with run(tmp_path) as (directory, daily, fake, clock):
        qq, wx = daily.channels["qq"], daily.channels["ilink"]
        user, neighbor = message(), message(sender="neighbor")
        other_channel = message("ilink")
        assert "权限" in await qq.command(user, "pov first")
        for channel, target in ((qq, user), (qq, neighbor), (wx, other_channel)):
            await authorize(channel, target, auto=False)
            assert "第三人称限知" in await channel.command(target, "pov")
        await capture(directory, qq, user, clock)
        clock.advance(seconds=1)
        day = datetime.fromtimestamp(clock(), ZoneInfo("Asia/Shanghai")).date()
        initial = await preflight(qq, user.user, day)
        assert initial["narration"] == "third"
        assert "可用选项" in await qq.command(user, "pov unknown")
        assert "第二人称" in await qq.command(user, "pov second")
        with pytest.raises(Rejected, match="snapshot_changed"):
            await queue_manual(qq, user.user, initial, "generate_only")
        changed = await preflight(qq, user.user, day)
        assert changed["narration"] == "second" and changed["snapshot"] != initial["snapshot"]
        key = await queue_manual(qq, user.user, changed, "generate_only")
        assert "自由选择" in await qq.command(user, "pov free")
        assert "第三人称限知" in await qq.command(neighbor, "pov")
        assert "第三人称限知" in await wx.command(other_channel, "pov")
        await daily.tick()
        assert (await preflight(qq, user.user, day))["narration"] == "second"
        assert len(fake.calls) == 1
        assert NARRATION["second"][1] in fake.calls[0][0][0]["content"]
        store = qq.bot.store
        before = await store._rows("SELECT title,body FROM dw_articles WHERE id=?", (key,))
        assert before
        await qq.command(user, "pov first")
        assert await store._rows("SELECT title,body FROM dw_articles WHERE id=?", (key,)) == before
        await qq.command(user, "off")
        await authorize(qq, user, auto=False)
        assert "第三人称限知" in await qq.command(user, "pov")


async def test_pending_w5_snapshot_retains_original_skill(tmp_path):
    async with run(tmp_path) as (directory, daily, fake, clock):
        channel, user = daily.channels["qq"], message()
        await authorize(channel, user, auto=False)
        await capture(directory, channel, user, clock)
        clock.advance(seconds=1)
        day = datetime.fromtimestamp(clock(), ZoneInfo("Asia/Shanghai")).date()
        current = await preflight(channel, user.user, day)
        legacy = await preflight(
            channel, user.user, day, cutoff=current["cutoff"], queued_writing=(None, None)
        )
        key = await queue_manual(channel, user.user, current, "generate_only")
        await channel.bot.store._write(
            "UPDATE dw_jobs SET snapshot=?,narration=NULL,skill_version=NULL WHERE id=?",
            (legacy["snapshot"], key),
        )
        await channel.command(user, "pov first")
        await daily.tick()
        assert len(fake.calls) == 1
        assert fake.calls[0][0][0]["content"] == instructions("D", version=W5_VERSION)
        payload = fake.calls[0][0][1]["content"].splitlines()[1]
        assert "narration" not in json.loads(payload)


async def test_scheduled_task_freezes_the_users_preference(tmp_path):
    async with run(tmp_path) as (directory, daily, fake, clock):
        channel, user = daily.channels["qq"], message()
        await authorize(channel, user)
        await capture(directory, channel, user, clock)
        assert "自由选择" in await channel.command(user, "pov free")
        clock.advance(days=1)
        key = await daily.schedule(channel, user.user, execute=False)
        assert key
        await channel.command(user, "pov third")
        await daily.tick()
        assert len(fake.calls) == 1
        assert NARRATION["free"][1] in fake.calls[0][0][0]["content"]
        assert await channel.bot.store._rows(
            "SELECT narration,skill_version FROM dw_jobs WHERE id=?", (key,)
        ) == [("free", WRITING_VERSION)]
