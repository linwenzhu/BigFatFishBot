import time
from datetime import datetime, timezone
from uuid import uuid4
from zoneinfo import ZoneInfo

from bigfatfish.bot import Bot
from bigfatfish.budget import conservative_input
from bigfatfish.conversation import GenerationRequest, TurnLimits
from bigfatfish.conversation_budget import prepared_data, used_history, within_limit
from bigfatfish.conversation_context import ConversationContext, snapshot
from bigfatfish.messages import Message
from bigfatfish.model import Completion
from bigfatfish.persona.config import Persona
from bigfatfish.persona.prompt import PromptBuilder
from bigfatfish.settings import Settings
from bigfatfish.sillytavern import finalize_native, skill_legacy
from bigfatfish.store import Store, fingerprint
from bigfatfish.temporal import TurnTime, build_temporal, inject_time_context

TZ = ZoneInfo("Asia/Shanghai")


def at(year: int, month: int, day: int, hour: int, minute: int) -> int:
    return int(datetime(year, month, day, hour, minute, tzinfo=TZ).timestamp())


def stamp(epoch: int) -> str:
    return datetime.fromtimestamp(epoch, TZ).strftime("%Y-%m-%d %H:%M")


def context(now: int, turns: list[TurnTime], zone: str = "Asia/Shanghai"):
    return build_temporal(now, zone, turns)


def test_t01_same_day_has_no_day_boundary():
    now = at(2026, 12, 6, 10, 30)
    block = context(now, [TurnTime(1, at(2026, 12, 6, 9, 0), "inbound")]).block([1])
    assert "当前时间：2026-12-06 10:30 星期日（Asia/Shanghai）" in block
    assert "上一次对话：2026-12-06 09:00（今天），间隔 1 小时 30 分" in block
    assert "自然日：同一天" in block
    assert "1. 2026-12-06 09:00（今天）" in block


def test_t02_midnight_crossing_is_one_natural_day():
    now = at(2026, 12, 6, 0, 1)
    block = context(now, [TurnTime(1, at(2026, 12, 5, 23, 59))]).block([1])
    assert "上一次对话：2026-12-05 23:59（昨天），间隔 2 分钟" in block
    assert "自然日：已跨 1 个自然日（上次 2026-12-05，今天 2026-12-06）" in block
    assert "1. 2026-12-05 23:59（昨天）" in block


def test_t03_yesterday_tomorrow_plan_has_both_message_and_current_date():
    # "明天考试" said at 12-05 20:00 means 12-06; the block exposes both dates.
    now = at(2026, 12, 6, 9, 0)
    block = context(now, [TurnTime(1, at(2026, 12, 5, 20, 0))]).block([1])
    assert "1. 2026-12-05 20:00（昨天）" in block
    assert "当前时间：2026-12-06 09:00" in block
    assert "以该条消息发生时的日期为准" in block


def test_t04_day_before_yesterday_and_day_after_tomorrow():
    # "后天" said at 12-04 21:00 means 12-06; two natural days have passed.
    now = at(2026, 12, 6, 10, 0)
    block = context(now, [TurnTime(1, at(2026, 12, 4, 21, 0))]).block([1])
    assert "自然日：已跨 2 个自然日" in block
    assert "1. 2026-12-04 21:00（前天）" in block
    assert "当前时间：2026-12-06 10:00" in block


def test_t05_seven_days_later_reports_gap():
    now = at(2026, 12, 6, 10, 0)
    block = context(now, [TurnTime(1, at(2026, 11, 29, 10, 0))]).block([1])
    assert "间隔 7 天" in block
    assert "已跨 7 个自然日" in block
    assert "1. 2026-11-29 10:00（7 天前）" in block


def test_t06_user_timezone_changes_local_day_and_label():
    instant = at(2026, 12, 6, 8, 30)
    turn = instant - 3600
    shanghai = context(instant, [TurnTime(1, turn)], "Asia/Shanghai").block([1])
    los_angeles = context(instant, [TurnTime(1, turn)], "America/Los_Angeles").block([1])
    assert "2026-12-06 08:30 星期日（Asia/Shanghai）" in shanghai
    assert "2026-12-05 16:30 星期六（America/Los_Angeles）" in los_angeles
    assert "1. 2026-12-06 07:30（今天）" in shanghai
    assert "1. 2026-12-05 15:30（今天）" in los_angeles


def test_t06b_dst_transition_uses_the_configured_zone():
    def utc(hour: int, minute: int) -> int:
        return int(datetime(2026, 3, 8, hour, minute, tzinfo=timezone.utc).timestamp())

    before = context(utc(9, 59), [], "America/Los_Angeles").block()
    after = context(utc(10, 1), [], "America/Los_Angeles").block()
    assert "2026-03-08 01:59 星期日（America/Los_Angeles）" in before
    assert "2026-03-08 03:01 星期日（America/Los_Angeles）" in after


def test_t07_month_boundary():
    now = at(2026, 12, 1, 0, 1)
    block = context(now, [TurnTime(1, at(2026, 11, 30, 23, 59))]).block([1])
    assert "已跨 1 个自然日（上次 2026-11-30，今天 2026-12-01）" in block
    assert "1. 2026-11-30 23:59（昨天）" in block


def test_t08_year_boundary():
    now = at(2027, 1, 1, 0, 1)
    block = context(now, [TurnTime(1, at(2026, 12, 31, 23, 59))]).block([1])
    assert "已跨 1 个自然日（上次 2026-12-31，今天 2027-01-01）" in block
    assert "1. 2026-12-31 23:59（昨天）" in block


async def seed_turn(
    store: Store,
    user: str,
    *,
    created: int,
    question: str,
    answer: str,
    origin: str = "",
    receipt: int | None = None,
) -> int:
    await store.db.execute(
        "INSERT OR IGNORE INTO users (id,state,consent,notice,created) "
        "VALUES (?, 'allowed', 1, 0, ?)",
        (user, created),
    )
    event = uuid4().hex
    await store.db.execute(
        "INSERT INTO conversation_events "
        "(id,user_id,persona_id,persona_version,created,turn_id,origin_hash) "
        "VALUES (?,?,?,?,?,NULL,?)",
        (event, user, "shen_jianwei", 1, created, fingerprint(origin) if origin else ""),
    )
    cursor = await store.db.execute(
        "INSERT INTO turns (user_id,persona_id,persona_version,question,answer,event_id) "
        "VALUES (?,?,?,?,?,?)",
        (user, "shen_jianwei", 1, question, answer, event),
    )
    turn_id = cursor.lastrowid
    await store.db.execute("UPDATE conversation_events SET turn_id=? WHERE id=?", (turn_id, event))
    if origin and receipt is not None:
        await store.db.execute(
            "CREATE TABLE IF NOT EXISTS inbound_tasks ("
            "id TEXT PRIMARY KEY, channel TEXT NOT NULL, user_scope TEXT NOT NULL, "
            "message_key TEXT NOT NULL UNIQUE, digest TEXT NOT NULL, payload TEXT, "
            "generation TEXT NOT NULL, phase TEXT NOT NULL, batch_id TEXT, persona_id TEXT, "
            "created INTEGER NOT NULL, updated INTEGER NOT NULL, "
            "attempts INTEGER NOT NULL DEFAULT 0)"
        )
        await store.db.execute(
            "INSERT INTO inbound_tasks VALUES (?,?,?,?,?,NULL,'','completed',NULL,NULL,?,?,0)",
            (uuid4().hex, "ilink", user, origin, "digest", receipt, receipt),
        )
    return turn_id


async def test_t09_restart_keeps_history_times(tmp_path):
    path = tmp_path / "db"
    created = at(2026, 12, 5, 20, 0)
    receipt = created - 33
    async with Store.open(path) as store:
        turn = await seed_turn(
            store,
            "u",
            created=created,
            question="q",
            answer="a",
            origin="task-key",
            receipt=receipt,
        )
    async with Store.open(path) as store:
        rows = await store.history_with_times("u", 10, persona_id="shen_jianwei")
        assert rows == [(turn, "q", "a", receipt, "inbound")]


async def test_t10_users_and_channels_are_isolated(tmp_path):
    async with Store.open(tmp_path / "db") as store:
        a = await seed_turn(store, "a", created=at(2026, 12, 5, 9, 0), question="qa", answer="aa")
        await seed_turn(store, "b", created=at(2026, 12, 5, 10, 0), question="qb", answer="ab")
        rows = await store.history_with_times("a", 10, persona_id="shen_jianwei")
        assert rows == [(a, "qa", "aa", at(2026, 12, 5, 9, 0), "event")]
        block = context(at(2026, 12, 6, 9, 0), [TurnTime(a, rows[0][3])]).block([a])
        assert "10:00" not in block

    # Separate channel stores must not leak even with the same user identifier.
    async with (
        Store.open(tmp_path / "qq") as qq,
        Store.open(tmp_path / "wechat") as wechat,
    ):
        qq_turn = await seed_turn(
            qq, "same", created=at(2026, 12, 5, 8, 0), question="qq-only", answer="qq"
        )
        wx_turn = await seed_turn(
            wechat, "same", created=at(2026, 12, 5, 9, 0), question="wx-only", answer="wx"
        )
        assert await qq.history_with_times("same", 10, persona_id="shen_jianwei") == [
            (qq_turn, "qq-only", "qq", at(2026, 12, 5, 8, 0), "event")
        ]
        assert await wechat.history_with_times("same", 10, persona_id="shen_jianwei") == [
            (wx_turn, "wx-only", "wx", at(2026, 12, 5, 9, 0), "event")
        ]


def test_t11_real_day_does_not_advance_fiction_time():
    block = context(at(2026, 12, 6, 9, 0), [TurnTime(1, at(2026, 12, 5, 20, 0))]).block([1])
    assert "现实日期变化不自动推进虚构剧情中的时间、地点或人物位置" in block


def test_t12_unconfirmed_plans_are_not_facts():
    block = context(at(2026, 12, 6, 9, 0), [TurnTime(1, at(2026, 12, 5, 20, 0))]).block([1])
    assert "尚未确认结果的计划不当作已经发生" in block


async def test_t13_missing_time_is_not_fabricated(tmp_path):
    async with Store.open(tmp_path / "db") as store:
        turn = await seed_turn(store, "u", created=0, question="q", answer="a")
        rows = await store.history_with_times("u", 10, persona_id="shen_jianwei")
        assert rows == [(turn, "q", "a", None, "event")]
    block = context(at(2026, 12, 6, 9, 0), [TurnTime(turn, None)]).block([turn])
    assert "1. 时间未知（不推测日期）" in block
    assert "1970" not in block
    assert "上一次对话：时间未知（不推测日期）" in block


def trim_persona() -> Persona:
    return Persona.model_validate(
        {
            "id": "trim",
            "name": "裁剪测试",
            "core": "核心设定" * 10,
            "voice": "稳定语气" * 10,
            "roleplay": {"relationship": "队友", "scenario": "私聊"},
        }
    )


def test_t14_trimmed_history_keeps_metadata_aligned():
    persona = trim_persona()
    times = {index: at(2026, 12, 5, 10 + index, 0) for index in range(1, 7)}
    history = [(index, "问题" * 30, "回答" * 30) for index in range(1, 7)]
    temporal = context(at(2026, 12, 6, 9, 0), [TurnTime(index, at) for index, at in times.items()])
    prompt = PromptBuilder(1100).assemble(
        persona,
        "当前消息",
        history,
        ("", ""),
        reserve=temporal.reserve_chars(),
    )
    included = set(prompt.history_inputs)
    assert 0 < len(included) < len(history)
    block = temporal.block(prompt.history_inputs)
    for index in times:
        assert (stamp(times[index]) in block) == (index in included)


def test_t15_native_fallback_and_legacy_share_the_same_block():
    persona = trim_persona()
    times = [at(2026, 12, 5, 20, 0), at(2026, 12, 5, 21, 0), at(2026, 12, 6, 8, 0)]
    history = [(index, f"问题{index}", f"回答{index}") for index in range(1, 4)]
    temporal = context(
        at(2026, 12, 6, 9, 0),
        [TurnTime(turn, at) for (turn, _, _), at in zip(history, times, strict=True)],
    )
    shaped = snapshot(persona, "当前", history, lambda _: False)
    context_rows = ConversationContext(
        persona=shaped,
        history=tuple(history),
        memory=(),
        evidence=(),
        state_json="{}",
        prior_tool_dialogue=(),
        rules="规则",
        state_instructions="",
        tool_followup=False,
        temporal=temporal,
    )
    request = GenerationRequest(
        user="u",
        persona="trim",
        version=1,
        turn_id="t",
        text="当前",
        events=frozenset(),
        make_prompt=lambda structured: [],
        max_tokens=200,
        model_options={},
        narrative=False,
        plot=False,
        director=False,
        purpose="chat",
        context=context_rows,
        limits=TurnLimits(2, 80_000, 50_000),
    )
    fallback, used = skill_legacy(request, False)
    expected = temporal.block(tuple(turn for turn, _, _ in history))
    assert any(row["role"] == "system" and row["content"] == expected for row in fallback)
    assert used.history == tuple(turn for turn, _, _ in history)

    native = [{"role": "system", "content": "卡片"}]
    for _, question, answer in history:
        native.extend(
            [
                {"role": "user", "content": question},
                {"role": "assistant", "content": answer},
            ]
        )
    native.append({"role": "user", "content": "当前"})
    assert used_history(context_rows, native, False) == used.history
    legacy = PromptBuilder(2000).assemble(
        persona,
        "当前",
        history,
        ("", ""),
        reserve=temporal.reserve_chars(),
    )
    assert temporal.block(legacy.history_inputs) == expected
    injected = inject_time_context(legacy.messages, expected)
    assert injected[-2] == {"role": "system", "content": expected}


def test_injection_places_block_before_current_user_message():
    messages = [
        {"role": "system", "content": "规则"},
        {"role": "user", "content": "旧问题"},
        {"role": "assistant", "content": "旧回答"},
        {"role": "user", "content": "当前"},
    ]
    result = inject_time_context(messages, "时间块")
    assert result[0]["content"] == "规则"
    assert result[1]["content"] == "旧问题"
    assert result[3] == {"role": "system", "content": "时间块"}
    assert result[4] == {"role": "user", "content": "当前"}
    assert messages[3] == {"role": "user", "content": "当前"}


class RecordingModel:
    name = "test-model"

    def __init__(self):
        self.calls = []

    async def complete(self, messages, *, max_tokens, json_mode=False):
        self.calls.append(messages)
        return Completion("答复", 3, 2)


async def test_bot_final_prompt_carries_time_context(tmp_path):
    async with Store.open(tmp_path / "db") as store:
        settings = Settings(
            _env_file=None,
            admin_ids=frozenset(),
            merge_seconds=0,
            history_turns=4,
            compress_after_turns=64,
            user_per_minute=120,
        )
        model = RecordingModel()
        bot = Bot(settings, store, model)
        replies = []

        async def reply(chunk, index):
            replies.append(chunk)

        message = Message(
            channel="ilink",
            account="one",
            sender="friend",
            message_id="m1",
            text="第一轮",
            reply=reply,
        )
        await store.register(message.user)
        await store.db.execute(
            "UPDATE users SET state='allowed', consent=1 WHERE id=?", (message.user,)
        )

        await bot.handle([message])
        first = model.calls[-1]
        first_blocks = [row["content"] for row in first if "时间上下文" in row["content"]]
        assert len(first_blocks) == 1
        assert "无可用历史" in first_blocks[0]

        await store.db.execute(
            "UPDATE conversation_events SET created=? WHERE user_id=?",
            (int(time.time()) - 86400, message.user),
        )
        second_message = Message(
            channel="ilink",
            account="one",
            sender="friend",
            message_id="m2",
            text="第二轮",
            reply=reply,
        )
        await bot.handle([second_message])
        final = model.calls[-1]
        blocks = [
            row["content"]
            for row in final
            if row["role"] == "system" and "时间上下文" in row["content"]
        ]
        assert len(blocks) == 1
        assert "当前时间" in blocks[0]
        assert "上一次对话" in blocks[0]
        assert "昨天" in blocks[0]
        assert final[-1] == {"role": "user", "content": "第二轮"}


def native_request(context_rows, *, max_tokens=400):
    return GenerationRequest(
        user="u",
        persona="trim",
        version=1,
        turn_id="t",
        text="当前",
        events=frozenset(),
        make_prompt=lambda structured: [],
        max_tokens=max_tokens,
        model_options={},
        narrative=False,
        plot=False,
        director=False,
        purpose="chat",
        context=context_rows,
        limits=TurnLimits(2, 80_000, 50_000),
    )


def test_st_effective_limit_reserves_the_final_block():
    persona = trim_persona()
    history = [(index, f"问题{index}", f"回答{index}") for index in range(1, 4)]
    times = [at(2026, 12, 5, 20, 0), at(2026, 12, 6, 9, 0), at(2026, 12, 6, 10, 0)]
    temporal = context(
        at(2026, 12, 6, 11, 0),
        [TurnTime(turn, at) for (turn, _, _), at in zip(history, times, strict=True)],
    )
    shaped = snapshot(persona, "当前", history, lambda _: False)
    base = ConversationContext(
        persona=shaped,
        history=tuple(history),
        memory=(),
        evidence=(),
        state_json="{}",
        prior_tool_dialogue=(),
        rules="规则",
        state_instructions="",
        tool_followup=False,
        context_tokens=4_000,
    )
    with_time = ConversationContext(**{**base.__dict__, "temporal": temporal})
    request_base = native_request(base)
    request_time = native_request(with_time)
    limit_base, _ = prepared_data(request_base, ["卡片"])
    limit_time, _ = prepared_data(request_time, ["卡片"])
    # The native maxContext must not shrink: SillyTavern may otherwise clip a
    # mandatory persona field. The block is fitted by dropping history instead.
    assert limit_base == limit_time == 4_000

    native = [{"role": "system", "content": "卡片"}]
    for _, question, answer in history:
        native.extend(
            [
                {"role": "user", "content": question},
                {"role": "assistant", "content": answer},
            ]
        )
    native.append({"role": "user", "content": "当前"})
    used = used_history(with_time, native, False)
    final, used_after = finalize_native(native, used, with_time, request_time, limit_time)
    assert any("时间上下文" in row["content"] for row in final)
    assert final[-1] == {"role": "user", "content": "当前"}
    assert within_limit(final, request_time, limit_time)
    assert used_after == used


def test_skill_fallback_fits_near_budget_with_temporal_block():
    persona = trim_persona()
    history = [(index, "问题" * 50, "回答" * 50) for index in range(1, 41)]
    times = [at(2026, 12, 5, 8, 0) + index * 3600 for index in range(1, 41)]
    temporal = context(
        at(2026, 12, 6, 12, 0),
        [TurnTime(turn, at) for (turn, _, _), at in zip(history, times, strict=True)],
    )
    shaped = snapshot(persona, "当前", history, lambda _: False)
    context_rows = ConversationContext(
        persona=shaped,
        history=tuple(history),
        memory=(),
        evidence=(),
        state_json="{}",
        prior_tool_dialogue=(),
        rules="规则",
        state_instructions="",
        tool_followup=False,
        temporal=temporal,
        context_tokens=20_000,
    )
    request = native_request(context_rows, max_tokens=1_600)
    messages, used = skill_legacy(request, False)
    assert 0 < len(used.history) < len(history)
    block = temporal.block(used.history)
    assert any(row["role"] == "system" and row["content"] == block for row in messages)
    limit, _ = prepared_data(request, [])
    assert within_limit(messages, request, limit)


def test_native_finalize_drops_oldest_history_when_the_block_does_not_fit():
    persona = trim_persona()
    history = [(index, f"问题{index}", f"回答{index}") for index in range(1, 4)]
    times = [at(2026, 12, 5, 20, 0), at(2026, 12, 6, 9, 0), at(2026, 12, 6, 10, 0)]
    temporal = context(
        at(2026, 12, 6, 11, 0),
        [TurnTime(turn, at) for (turn, _, _), at in zip(history, times, strict=True)],
    )
    shaped = snapshot(persona, "当前", history, lambda _: False)
    context_rows = ConversationContext(
        persona=shaped,
        history=tuple(history),
        memory=(),
        evidence=(),
        state_json="{}",
        prior_tool_dialogue=(),
        rules="规则",
        state_instructions="",
        tool_followup=False,
        temporal=temporal,
        context_tokens=4_000,
    )
    request = native_request(context_rows, max_tokens=100)
    native = [{"role": "system", "content": "卡片"}]
    for _, question, answer in history:
        native.extend(
            [
                {"role": "user", "content": question},
                {"role": "assistant", "content": answer},
            ]
        )
    native.append({"role": "user", "content": "当前"})
    used = used_history(context_rows, native, False)
    # Fit the block for two turns, so the three-turn block must drop one pair.
    limit = (
        conservative_input(native)
        + request.max_tokens
        + len(temporal.block(used[1:]).encode("utf-8"))
    )
    final, used_after = finalize_native(native, used, context_rows, request, limit)
    assert used_after == used[1:]
    assert used[0] not in used_after
    assert within_limit(final, request, limit)
    assert stamp(times[0]) not in temporal.block(used_after)
