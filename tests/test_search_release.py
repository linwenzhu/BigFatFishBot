import asyncio
import json
import sqlite3
import time
from contextlib import closing
from pathlib import Path

import httpx
import pytest
from test_agent_tools import Model, approved
from test_limited_view import FACTS, configure
from test_web_reliability import HIT, URL, module_settings, rest

from bigfatfish.agent.providers import DeepSeekSearchProvider
from bigfatfish.agent.runtime import UNVERIFIED_REPLY
from bigfatfish.bot import Bot
from bigfatfish.model import Completion
from bigfatfish.settings import Settings
from bigfatfish.store import TOOL_DIALOGUE_LIMIT, TOOL_DIALOGUE_TTL, Store

CATALOG = Path(__file__).resolve().parents[1] / "characters" / "vera" / "shen_jianwei.json"
SYNTHETIC_WEB_FACT = "公网样例中提及橙色灯塔观测值为 314"


class ReplyModel(Model):
    def __init__(self, citation="[S1]"):
        super().__init__()
        self.citation = citation

    async def complete(self, messages, **options):
        self.calls.append((messages, options))
        if "压缩同一用户" in messages[0]["content"]:
            return Completion('{"events":[],"reflections":[],"work":[],"shared":[]}', 10, 9)
        contents = [m.get("content") or "" for m in messages]
        reply = (
            f"{SYNTHETIC_WEB_FACT} {self.citation}"
            if any('"引用": "S1"' in content for content in contents)
            else f"刚才的回答是：{SYNTHETIC_WEB_FACT}"
            if any("当时的回复" in content for content in contents)
            else "正常聊天"
        )
        if options.get("json_mode"):
            reply = json.dumps({"reply": reply, "intention": None, "story": None})
        return Completion(reply, 12, 6)


def bind_provider(bot, responder=None):
    bot.agent.network.rest_search = DeepSeekSearchProvider(
        rest(responder or (lambda _: httpx.Response(200, json={"results": [HIT]})))
    )


async def test_published_vera_v4_keeps_canon_and_reload_preserves_scoped_state(tmp_path):
    candidate = json.loads(CATALOG.read_text())
    assert candidate["version"] == 4 and "APHELION" in candidate["tool_policy"]["fiction_topics"]
    assert candidate["profile"]["identity"]["version"]["text"] == str(candidate["version"])
    assert {"id", "voice", "story_tracks", "knowledge"} <= candidate.keys()

    public, plot, _, vault_config = configure(tmp_path)
    role_file = public / "fixture.json"
    v3 = json.loads(role_file.read_text()) | {
        "version": 3,
        "story_tracks": {"stage": "准备演出"},
        "visibility": "private",
    }
    v4 = v3 | {"version": 4, "tool_policy": {"fiction_topics": ["虚构档案室"]}}
    role_file.write_text(json.dumps(v3))
    async with Store.open(":memory:") as store:
        await approved(store, "a", "b")
        await store.grant_persona("a", "fixture", True)
        bot = Bot(
            Settings(_env_file=None, persona_dir=public, plot_dir=plot, experimental_director=True),
            store,
            ReplyModel(),
        )
        role = bot.personas.registry.get("fixture")
        vault = bot.plot.load(role)
        secret, _, _ = FACTS["identity"]
        assert await bot.plot.grant("a", role, "identity-1")
        assert await bot.plot.grant("a", role, "identity-2")
        original_plot = await bot.plot.view("a", role.id, vault)
        assert "identity" in original_plot[0]
        evidence = await store._rows(
            "SELECT user_id,persona_id,clue_id,revision FROM plot_evidence"
        )
        await bot.memories.remember("a", role.id, 3, "我喜欢音乐")
        memory = await bot.memories.rows("a", role.id)
        await store.record_chat(
            "a",
            role.id,
            3,
            "先做排练",
            "好，下一场排练开始了",
            ("fixture", 10, 5),
            director_updates=[("story", "stage", "ongoing", "排练已开始")],
        )
        director = await bot.director.view("a", role, vault.protects)
        assert director["story"]["stage"]["状态"] == "ongoing"
        director_sources = await store._rows("SELECT * FROM director_sources")
        role_file.write_text(json.dumps(v4 | {"version": 3}))
        assert "提高版本号" in await bot.personas.admin_command("reload")
        role_file.write_text(json.dumps(v4))
        assert "重新加载" in await bot.personas.admin_command("reload")
        updated = bot.personas.registry.get("fixture")
        assert updated.version == 4
        assert updated.core == role.core and updated.story_tracks == role.story_tracks
        assert await bot.plot.view("a", role.id, bot.plot.load(updated)) == original_plot
        assert not (await bot.plot.view("b", role.id, bot.plot.load(updated)))[0]
        assert not await bot.personas.permitted("b", updated)
        assert secret not in json.dumps(v4)
        assert json.loads((plot / "fixture.json").read_text()) == vault_config
        assert await bot.memories.rows("a", role.id) == memory
        assert await bot.director.view("a", updated, vault.protects) == director
        assert await store._rows("SELECT * FROM director_sources") == director_sources
        role_file.write_text(json.dumps(v3))
        assert "重新加载" in await bot.personas.admin_command("rollback fixture 3")
        assert bot.personas.registry.get(role.id) == role
        assert (
            await store._rows("SELECT user_id,persona_id,clue_id,revision FROM plot_evidence")
            == evidence
        )


async def test_remember_web_reply_after_restart_without_archiving(web_db):
    path, cfg = web_db
    async with Store.open(path) as store:
        await approved(store, "alice")
        bot = Bot(cfg, store, ReplyModel())
        bind_provider(bot)
        assert URL in await bot.chat("alice", "DeepSeek 最新模型", origin="search")
        initial = await store.recent_tool_dialogue("alice", "default", referring=False)
        assert initial and SYNTHETIC_WEB_FACT in initial[0][1]
        assert not await store.history("alice", 10)

    async with Store.open(path) as store:
        bot = Bot(cfg, store, ReplyModel())
        assert SYNTHETIC_WEB_FACT in await bot.chat("alice", "换种说法。", origin="follow")
        assert "当时的回复" in str(bot.model.calls[-1])
        assert not await store.history("alice", 10)
        rows = await store._rows("SELECT expires,direct FROM tool_dialogue ORDER BY direct DESC")
        assert len(rows) == 2 and rows[0][0] == rows[1][0]
        assert await bot.chat("alice", "聊聊音乐", origin="next") == "正常聊天"
        for i in range(4):
            await bot.chat("alice", f"秋天的音乐 {i}", origin=f"reg-{i}")
        await bot.compact("alice")
        archive_calls = [
            messages for messages, _ in bot.model.calls if "压缩同一用户" in messages[0]["content"]
        ]
        assert archive_calls and SYNTHETIC_WEB_FACT not in str(archive_calls)
        assert SYNTHETIC_WEB_FACT not in str(await bot.memories.rows("alice", "default"))


@pytest.fixture
def web_db(tmp_path):
    return tmp_path / "release.sqlite3", module_settings(history_turns=2, compress_after_turns=2)


@pytest.mark.parametrize("citation", ["", "[S999]", "https://fabricated.example"])
async def test_missing_or_invalid_citation_cannot_publish_factual_answer(citation):
    async with Store.open(":memory:") as store:
        await approved(store, "alice")
        bot = Bot(module_settings(), store, ReplyModel(citation=citation))
        bind_provider(bot)
        reply = await bot.chat("alice", "DeepSeek 最新模型", origin="search")
        assert reply == UNVERIFIED_REPLY
        assert await store.latest_tool_sources("alice", "default") == ("", [])
        [(question, answer, _)] = await store.recent_tool_dialogue(
            "alice", "default", referring=True
        )
        assert "DeepSeek" in question and answer == UNVERIFIED_REPLY
        assert len(bot.model.calls) == 1


async def test_new_search_topic_clears_old_entity_even_when_no_results():
    outbound = []

    def respond(request):
        query = json.loads(request.content)["query"]
        outbound.append(query)
        return httpx.Response(200, json={"results": [HIT] if "DeepSeek" in query else []})

    async with Store.open(":memory:") as store:
        await approved(store, "alice")
        bot = Bot(module_settings(), store, ReplyModel())
        bind_provider(bot, respond)
        assert URL in await bot.chat("alice", "DeepSeek 最新模型")
        assert (await store.search_session("alice", "default"))[0] == "DeepSeek"
        assert "没有取得" in await bot.chat("alice", "AnotherProduct 最新版本")
        assert await store.search_session("alice", "default") is None
        assert "哪个公开" in await bot.chat("alice", "它的价格呢？")
        assert len(outbound) == 2 and "DeepSeek" not in outbound[1]
        history = await store.recent_tool_dialogue("alice", "default", referring=True)
        assert len(history) == 1 and "AnotherProduct" in history[0][0]
        await bot.chat("alice", "换个话题，聊音乐。")
        assert not await store.recent_tool_dialogue("alice", "default", referring=True)


async def test_tool_dialogue_cache_and_context_boundaries_between_users_and_roles(tmp_path):
    public, plot, _, _ = configure(tmp_path)
    role_file = public / "fixture.json"
    role_file.write_text(json.dumps(json.loads(role_file.read_text()) | {"visibility": "private"}))
    attempted = []

    def handle(request):
        attempted.append(json.loads(request.content))
        return httpx.Response(200, json={"results": [HIT]})

    async with Store.open(":memory:") as store:
        await approved(store, "alice", "bob")
        await store.grant_persona("alice", "fixture", True)
        bot = Bot(module_settings(persona_dir=public, plot_dir=plot), store, ReplyModel())
        bind_provider(bot, handle)
        await store.save_turn("alice", "合成的普通用户私聊", "普通角色回复")
        await store.save_turn("alice", "合成的同人角色私聊", "角色剧情", persona_id="fixture")
        assert URL in await bot.chat("alice", "DeepSeek 最新模型")
        role = bot.personas.registry.get("fixture")
        assert not await store.recent_tool_dialogue("alice", role.id, referring=True)
        assert URL in await bot.chat("alice", "DeepSeek 最新模型", persona=role)
        assert "合成的同人角色私聊" in str(bot.model.calls[-1])
        assert "合成的普通用户私聊" not in str(bot.model.calls[-1])
        assert not await store.recent_tool_dialogue("bob", role.id, referring=True)
        assert URL in await bot.chat("bob", "DeepSeek 最新模型")
        assert len(attempted) == 1
        assert "私聊" not in json.dumps(attempted, ensure_ascii=False)
        assert "私聊" not in str(bot.model.calls[-1])
        await store.reset("alice", forget=True)
        assert not await store.recent_tool_dialogue("alice", "default", referring=True)
        assert not await store.recent_tool_dialogue("alice", role.id, referring=True)
        assert await store.recent_tool_dialogue("bob", "default", referring=True)
        assert await bot.chat("alice", "还记得刚才？") == ""


async def test_tool_dialogue_expiry_capacity_and_reset():
    async with Store.open(":memory:") as store:
        await approved(store, "alice")
        now = int(time.time())
        for i in range(6):
            assert await store.record_chat(
                "alice",
                "default",
                1,
                f"公开问题 {i}",
                f"触发回答 {i}",
                None,
                origin=f"external-{i}",
                external=True,
            )
        assert len(await store._rows("SELECT * FROM tool_dialogue")) == TOOL_DIALOGUE_LIMIT
        [(question, answer, expiry)] = await store.recent_tool_dialogue(
            "alice", "default", referring=True
        )
        assert (question, answer) == ("公开问题 5", "触发回答 5")
        assert now + TOOL_DIALOGUE_TTL <= expiry <= int(time.time()) + TOOL_DIALOGUE_TTL
        await store._write("UPDATE tool_dialogue SET expires=?", (now - 1,))
        assert not await store.recent_tool_dialogue("alice", "default", referring=True)
        await store.expire_tool_dialogue()
        assert not await store._rows("SELECT 1 FROM tool_dialogue")
        assert not await store._rows("SELECT 1 FROM conversation_events")
        await store.record_chat("alice", "default", 1, "公开问题", "公开回答", None, external=True)
        await store.reset("alice", persona_id="default")
        assert not await store.recent_tool_dialogue("alice", "default", referring=True)


async def test_withdrawal_during_tool_followup_drops_the_reply_and_its_context():
    started = asyncio.Event()
    release = asyncio.Event()

    class HeldReply(ReplyModel):
        async def complete(self, messages, **options):
            if any("当时的回复" in (m.get("content") or "") for m in messages):
                started.set()
                await release.wait()
            return await super().complete(messages, **options)

    async with Store.open(":memory:") as store:
        await approved(store, "alice")
        bot = Bot(module_settings(), store, HeldReply())
        bind_provider(bot)
        assert URL in await bot.chat("alice", "DeepSeek 最新模型")
        pending = asyncio.create_task(bot.chat("alice", "刚才的回答是什么？"))
        await asyncio.wait_for(started.wait(), timeout=1)
        await store.reset("alice", forget=True)
        release.set()
        assert await pending == ""
        assert await store.latest_tool_sources("alice", "default") == ("", [])
        assert await store.search_session("alice", "default") is None
        assert not await store._rows("SELECT 1 FROM tool_dialogue")


@pytest.mark.parametrize("version", [8, 9])
async def test_v8_and_initial_v9_upgrade_and_restore_backup(tmp_path, version):
    path = tmp_path / "prior.sqlite3"
    async with Store.open(path) as store:
        await approved(store, "alice")
        await store.save_turn("alice", "合成旧问题", "合成旧答案")
        await Bot(Settings(_env_file=None), store, Model()).memories.remember(
            "alice", "default", 1, "合成长期记忆"
        )
    with closing(sqlite3.connect(path)) as raw:
        raw.execute("DROP TABLE tool_dialogue")
        if version == 8:
            raw.execute("DROP TABLE search_sessions")
            raw.execute("DROP TABLE network_daily")
        raw.execute(f"PRAGMA user_version={version}")
        raw.commit()

    from bigfatfish.files import backup_database

    for _ in range(2):
        async with Store.open(path) as store:
            assert await store._rows("PRAGMA user_version") == [(9,)]
            assert await store._rows("PRAGMA integrity_check") == [("ok",)]
            assert await store._rows("PRAGMA foreign_key_check") == []
            assert len(await store.history("alice", 1)) == 1
            assert await store._rows("SELECT content FROM memory_items") == [("合成长期记忆",)]
    (backup,) = (tmp_path / "backups").glob("*.sqlite3")
    rollback = tmp_path / "restore" / "bot.sqlite3"
    backup_database(backup, rollback)
    with closing(sqlite3.connect(rollback)) as raw:
        assert raw.execute("PRAGMA user_version").fetchone() == (version,)
        assert raw.execute("PRAGMA integrity_check").fetchone() == ("ok",)
        assert not raw.execute("PRAGMA foreign_key_check").fetchall()
        assert raw.execute("SELECT question FROM turns").fetchall() == [("合成旧问题",)]
        assert raw.execute("SELECT content FROM memory_items").fetchall() == [("合成长期记忆",)]
