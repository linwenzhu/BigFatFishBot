import json

from test_bot import Harness

from bigfatfish.model import ModelUnavailable
from bigfatfish.persona.archive import plan_window
from bigfatfish.store import Store


async def test_low_budget_never_deletes_unreviewed_turn_or_sensitive_as_budget_deferred():
    async with Store.open(":memory:") as store:
        app = Harness(store, context_chars=1000, history_turns=2, compress_after_turns=2)
        actor = await app.approve_and_consent("a")
        questions = [
            "安全段落初始" + "普通内容。" * 180 + "末尾出现在归档中",
            "一定不能跳过的普通内容",
            "近期第一个",
            "近期第二个",
        ]
        for question in questions:
            await store.save_turn(actor, question, "安全答复。")
        await app.bot.compact(actor)
        assert len(await store.history(actor, 10)) == 4
        assert await store._rows("SELECT user_offset FROM archive_progress")
        assert "一定不能跳过的普通内容" not in str(app.model.calls[0])
        while await store._rows("SELECT user_offset FROM archive_progress"):
            await app.bot.compact(actor)
        # The follower may fit this window or remain held for the next chat.
        retained = await store.history(actor, 10)
        reviewed = [p for c in app.model.calls for p in json.loads(c[-1]["content"])]
        assert "".join(p["user"] for p in reviewed if p["turn"] == 1) == questions[0]
        assert any(q == questions[1] for _, q, _ in retained) or any(
            p["user"] == questions[1] for p in reviewed
        )


def test_empty_budget_distinguishes_excluded_and_unreviewed():
    rows = [(1, "我的密码不能保存", "", 0, 0), (2, "保留直到预算允许", "", 0, 0)]
    selected, packets, cursors = plan_window(rows, 0, lambda _: False)
    assert selected == [(1, "我的密码不能保存", "")]
    assert not packets
    assert cursors[1].done and 2 not in cursors


async def test_partial_offsets_survive_restart_and_failures_do_not_advance(tmp_path):
    db = tmp_path / "archive.sqlite3"
    async with Store.open(db) as store:
        app = Harness(store, context_chars=1000, history_turns=2, compress_after_turns=2)
        actor = await app.approve_and_consent("a")
        for question in ("长度需要分片" * 140, "归档后续", "第三轮", "第四轮"):
            await store.save_turn(actor, question, "普通回复")
        await app.bot.compact(actor)
        offsets = await store._rows("SELECT user_offset,character_offset FROM archive_progress")
        assert offsets and offsets[0][0] > 0
    async with Store.open(db) as store:
        app = Harness(store, context_chars=1000, history_turns=2, compress_after_turns=2)

        async def fail(*args, **options):
            raise ModelUnavailable("synthetic")

        app.model.complete = fail
        await app.bot.compact(actor)
        assert (
            await store._rows("SELECT user_offset,character_offset FROM archive_progress")
            == offsets
        )
        assert len(await store.history(actor, 10)) == 4
    async with Store.open(db) as store:
        app = Harness(store, context_chars=1000, history_turns=2, compress_after_turns=2)
        await store.save_turn(actor, "归档重试等待的第一轮", "普通回复")
        await store.save_turn(actor, "归档重试等待的第二轮", "普通回复")
        await app.bot.compact(actor)
        assert (
            await store._rows("SELECT user_offset,character_offset FROM archive_progress")
            != offsets
        )


def test_archive_parser_preserves_valid_short_citations_and_rejects_invalid_envelopes():
    import pytest
    from pydantic import ValidationError

    from bigfatfish.persona.memory import parse_archive_batch

    batch = parse_archive_batch(
        json.dumps(
            {
                "events": [
                    {
                        "content": "停演",
                        "sources": [{"turn": 1, "quote": "停演"}],
                        "inferred": False,
                    },
                    {"content": "拒绝", "sources": [{"turn": 2, "quote": "拒"}]},
                ],
            },
            ensure_ascii=False,
        )
    )
    assert [item.content for item in batch.events] == ["停演"]
    with pytest.raises(ValidationError):
        parse_archive_batch('{"events":[{"content":"x"}]}')
    with pytest.raises(ValidationError):
        parse_archive_batch('{"events":')
