import asyncio

from test_bot import Harness

from bigfatfish.dispatcher import Dispatcher
from bigfatfish.model import Completion
from bigfatfish.store import Store


async def test_live_lane_keeps_inflight_reply_and_followup_in_correct_personas(tmp_path):
    async with Store.open(tmp_path / "db") as store:
        app = Harness(store, persona_test_mode=True)
        user = await app.approve_and_consent("a")
        other = await app.approve_and_consent("b")
        await app.send("b", "/persona test-brief")
        started = asyncio.Event()
        release = asyncio.Event()
        captured = {}

        async def complete(messages, *, max_tokens):
            question = messages[-1]["content"]
            captured[question] = messages
            if question == "当前默认人格问题":
                started.set()
                await release.wait()
            return Completion("测试回复")

        app.model.complete = complete
        dispatcher = Dispatcher(app.bot.handle, 16, 0)
        async with asyncio.timeout(3):
            first = await dispatcher.submit(app.msg("a", "当前默认人格问题"))
            await started.wait()
            change = await dispatcher.submit(app.msg("a", "/persona test-brief"))
            new = await dispatcher.submit(app.msg("a", "新角色问题"))
            peer = await dispatcher.submit(app.msg("b", "其他用户问题"))
            assert await peer
            assert not new.done()
            release.set()
            assert all(await asyncio.gather(first, change, new))
            back = await dispatcher.submit(app.msg("a", "/persona default"))
            final = await dispatcher.submit(app.msg("a", "恢复默认后追问"))
            assert all(await asyncio.gather(back, final))
        await dispatcher.close(1)
        assert "默认助手" in captured["当前默认人格问题"][0]["content"]
        assert "数字编号" in captured["新角色问题"][0]["content"]
        assert "数字编号" in captured["其他用户问题"][0]["content"]
        assert "当前默认人格问题" not in str(captured["新角色问题"])
        assert "其他用户问题" not in str(captured["新角色问题"])
        assert "当前默认人格问题" in str(captured["恢复默认后追问"])
        assert "新角色问题" not in str(captured["恢复默认后追问"])
        assert [x[1] for x in await store.history(user, 5)] == [
            "当前默认人格问题",
            "恢复默认后追问",
        ]
        assert [x[1] for x in await store.history(user, 5, persona_id="test-brief")] == [
            "新角色问题",
        ]
        assert [x[1] for x in await store.history(other, 5, persona_id="test-brief")] == [
            "其他用户问题",
        ]


async def test_persona_compaction_and_reset_on_switch(tmp_path):
    async with Store.open(tmp_path / "db") as store:
        app = Harness(store, persona_test_mode=True, history_turns=2, compress_after_turns=2)
        user = await app.approve_and_consent("a")
        await app.send("a", "默认人格私有对话")
        await app.send("a", "/persona test-story")
        for question in ("角色专属事实", "专属二", "专属三", "专属四"):
            await app.send("a", question)
        compression = app.model.calls[-1][-1]["content"]
        assert "角色专属事实" in compression and "默认人格私有对话" not in compression
        assert await store.memory(user) == ("", "")
        assert any(
            item.content == "角色专属事实"
            for item in await app.bot.memories.rows(user, "test-story")
        )
        await app.send("a", "/reset")
        assert not await store.history(user, 5, persona_id="test-story")
        assert await store.history(user, 5)
        await app.send("a", "/forget")
        assert not await store.history(user, 5)
        assert await store.memory(user, persona_id="test-story") == ("", "")
        assert not await app.bot.memories.rows(user, "test-story")
