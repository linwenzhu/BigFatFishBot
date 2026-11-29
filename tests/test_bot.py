import asyncio
from itertools import count

from bigfatfish.bot import Bot
from bigfatfish.dispatcher import Dispatcher
from bigfatfish.messages import Message
from bigfatfish.model import Completion, ModelUnavailable
from bigfatfish.settings import Settings
from bigfatfish.store import Store


class RecordingModel:
    name = "test-model"

    def __init__(self):
        self.calls = []

    async def complete(self, messages, *, max_tokens, json_mode=False):
        self.calls.append(messages)
        if "压缩同一用户" in messages[0]["content"]:
            return Completion('{"events":[],"reflections":[],"work":[]}', 10, 8)
        if messages[-1]["content"] == "fail":
            raise ModelUnavailable("timeout")
        return Completion("答复 " + messages[-1]["content"], 3, 2)


class Harness:
    def __init__(self, storage, **config):
        self.ids = count()
        self.model = RecordingModel()
        self.store = storage
        self.replies = []
        config.setdefault("user_per_minute", 120)
        self.settings = Settings(
            _env_file=None,
            admin_ids={self.msg("owner", "").user},
            merge_seconds=0,
            **config,
        )
        self.bot = Bot(self.settings, storage, self.model)

    def msg(self, user, text, *, key=None, account="one"):
        async def reply(chunk, index):
            self.replies.append((user, account, chunk, index))

        return Message(
            channel="ilink",
            account=account,
            sender=user,
            message_id=str(next(self.ids) if key is None else key),
            text=text,
            reply=reply,
        )

    async def send(self, user, text, **kwargs):
        await self.bot.handle([self.msg(user, text, **kwargs)])
        return self.replies[-1][2] if self.replies else ""

    async def approve_and_consent(self, name, *, account="one"):
        code = self.msg(name, "", account=account).user
        await self.send(name, "/status", account=account)
        await self.send("owner", f"/allow {code}")
        assert "AI 生成" in await self.send(name, "/consent", account=account)
        assert "已记录同意" in await self.send(name, "/consent", account=account)
        return code


async def test_approval_consent_isolation_blocking_and_replay(tmp_path):
    path = tmp_path / "db"
    async with Store.open(path) as db:
        app = Harness(db)
        assert "请把申请编号" in await app.send("friend", "before-consent")
        assert "此命令需要管理员权限" in await app.send("friend", "/users")
        assert "此命令需要管理员权限" in await app.send("owner", "/users", account="two")
        assert app.model.calls == []
        user = app.msg("friend", "").user
        assert await db.history(user, 20) == []
        assert "已批准" in await app.send("owner", f"/allow {user}")
        assert "已记录同意" in await app.send("friend", "/consent")
        assert "答复 private-a" in await app.send("friend", "private-a", key="redelivery")
        count_after = len(app.replies)
        await app.send("friend", "private-a", key="redelivery")
        assert len(app.replies) == count_after
        await app.approve_and_consent("friend", account="two")
        await app.send("friend", "private-b", account="two", key="redelivery")
        assert "private-a" not in str(app.model.calls[-1])
        await app.send("friend", "again")
        assert "private-a" in str(app.model.calls[-1])
        assert "private-b" not in str(app.model.calls[-1])
        assert "已封禁" in await app.send("owner", f"/block {user}")
        replies = len(app.replies)
        await app.send("friend", "blocked")
        assert len(app.replies) == replies
        assert "模型请求 3 次" in await app.send("owner", "/usage all")

    async with Store.open(path) as reopened:
        app = Harness(reopened)
        await app.send("friend", "private-a", key="redelivery")
        assert not app.replies


async def test_compression_reset_and_forget(tmp_path):
    async with Store.open(tmp_path / "db") as db:
        app = Harness(db, history_turns=2, compress_after_turns=2)
        user = await app.approve_and_consent("friend")
        for text in ("请记住本次约定的代号是纸飞机", "two", "three", "four"):
            await app.send("friend", text)
        summary_prompt = app.model.calls[-1]
        assert "用户明确要求记住的非敏感事实" in summary_prompt[0]["content"]
        assert "纸飞机" in summary_prompt[-1]["content"]
        assert any(
            item.content == "纸飞机" and item.kind == "fact"
            for item in await app.bot.memories.rows(user, "default")
        )
        assert [row[1] for row in await db.history(user, 10)] == ["three", "four"]
        assert await db.usage(user) == (5, 22, 16)
        await app.send("friend", "/reset")
        assert await db.history(user, 10) == []
        await app.send("friend", "我的代号是什么")
        assert "纸飞机" in str(app.model.calls[-1])
        await app.send("friend", "/forget")
        assert await db.user(user) == ("allowed", False)
        assert await db.history(user, 10) == []
        assert await db.memory(user) == ("", "")
        assert not await app.bot.memories.rows(user, "default")
        assert await db.usage(user) == (0, 0, 0)
        assert "AI 生成" in await app.send("friend", "/consent")


async def test_limit_and_model_error(tmp_path):
    async with Store.open(tmp_path / "db") as db:
        app = Harness(db, user_per_minute=4)
        user = await app.approve_and_consent("friend")
        assert "模型暂时" in await app.send("friend", "fail")
        assert "答复" in await app.send("friend", "success")
        assert "太频繁" in await app.send("friend", "rate limit")
        assert await db.usage(user) == (1, 3, 2)


async def test_global_model_concurrency(tmp_path):
    async with Store.open(tmp_path / "db") as db:
        app = Harness(db, model_concurrency=1)
        await app.approve_and_consent("a")
        await app.approve_and_consent("b")
        arrived = asyncio.Event()
        release = asyncio.Event()
        calls = []

        async def complete(messages, *, max_tokens):
            calls.append(messages[-1]["content"])
            arrived.set()
            await release.wait()
            return Completion("ok")

        app.model.complete = complete
        dispatcher = Dispatcher(app.bot.handle, 8, 0)
        first = await dispatcher.submit(app.msg("a", "first"))
        second = await dispatcher.submit(app.msg("b", "second"))
        async with asyncio.timeout(2):
            await arrived.wait()
            assert len(calls) == 1
            release.set()
            assert all(await asyncio.gather(first, second))
        assert sorted(calls) == ["first", "second"]
        await dispatcher.close(1)
