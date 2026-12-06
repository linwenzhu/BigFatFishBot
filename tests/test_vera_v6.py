import json
from pathlib import Path

import httpx
import pytest

from bigfatfish.bot import Bot
from bigfatfish.model import Completion, DeepSeek
from bigfatfish.persona.prompt import PromptBuilder
from bigfatfish.persona.registry import load_persona
from bigfatfish.settings import Settings
from bigfatfish.store import Store

ROOT = Path(__file__).resolve().parents[1] / "characters/vera"
NAME = "shen_jianwei.json"
FORBIDDEN = "河图六号是隔离测试中未揭晓的答案"
FOUND = "星沙七号是隔离测试中已经揭晓的答案"


@pytest.fixture
def vera():
    return load_persona((ROOT / "versions/v6" / NAME).read_bytes(), NAME)


def test_v6_keeps_core_whole_and_sheds_optional_context_first(vera):
    normal = PromptBuilder(18000)
    tight = PromptBuilder(len(normal.core(vera)) + 225)
    prompt = tight.assemble(
        vera, "好啊", [(1, "长" * 720, "长" * 720)], ("", ""), json_history=True
    )
    for field, expected in (
        ("Character", vera.core),
        ("Relationship", vera.roleplay.relationship),
        ("Scenario", vera.roleplay.scenario),
        ("Voice", vera.voice),
    ):
        assert expected in prompt.messages[0]["content"]
        assert any(item.layer == field and not item.clipped for item in prompt.trace)
    assert "Dialogue Examples" not in prompt.messages[0]["content"]
    assert prompt.messages[-2] == {
        "role": "system",
        "content": f"Character Reminder\n{vera.roleplay.reminder}",
    }
    assert prompt.report()["characters_with_framing"] <= tight.context_chars


def test_examples_follow_recent_context_but_yield_to_new_topic(vera):
    build = PromptBuilder(18000)
    history = [(1, "拍点我没跟上", "先听副歌的回放。")]
    cold = build.assemble(vera, "啊", [], ("", ""))
    warm = build.assemble(vera, "啊", history, ("", ""))
    pivot = build.assemble(vera, "便利店门口有只猫", history, ("", ""))

    def selected(prompt, kind):
        return {
            entry.source.split(".")[-1]
            for entry in prompt.trace
            if entry.source.startswith(f"roleplay.{kind}.") and entry.included
        }

    assert selected(cold, "fixed_examples") == {"a-wechat-thread", "room-for-no"}
    assert selected(cold, "dynamic_examples") == set()
    assert "work-at-rehearsal" in selected(warm, "dynamic_examples")
    assert "everyday-interest" in selected(pivot, "dynamic_examples")
    assert "work-at-rehearsal" not in selected(pivot, "dynamic_examples")
    assert warm.history_inputs == (1,)
    assert all(p["role"] == "system" for p in cold.messages[:-1])
    assert "不属于本会话、记忆或正典" in cold.messages[0]["content"]


def test_workbook_is_archival_and_published_knowledge_still_retrieves(vera):
    v5 = load_persona((ROOT / "versions/v5" / NAME).read_bytes(), NAME)
    assert vera.version == 6 and vera.profile["identity"]["version"].text == "6"
    assert vera.source == v5.source
    assert vera.source.fields and len(v5.examples) == 51
    for attribute in (
        "id",
        "model",
        "finite_view",
        "visibility",
        "state_mode",
        "context_profile",
        "story_tracks",
        "relationship",
        "tool_policy",
        "reply_style",
    ):
        assert getattr(vera, attribute) == getattr(v5, attribute)
    for section in ("world", "story", "boundaries", "memory"):
        assert vera.profile[section] == v5.profile[section]
    prompt = PromptBuilder(18000).assemble(vera, "公司叫什么？", [], ("", ""))
    fixed = prompt.messages[0]["content"]
    assert "Character Knowledge" in fixed and "Meridian Entertainment" in fixed
    assert not any("!" in item.source for item in prompt.trace)


class ReplyBackend:
    name = "test-spy"

    def __init__(self):
        self.calls = []

    async def complete(self, messages, **options):
        self.calls.append((messages, options))
        return Completion(
            json.dumps({"reply": "本轮测试回复", "story": None, "intention": None}), 10, 5
        )


@pytest.fixture
def directories(tmp_path, vera):
    roles, plot = tmp_path / "roles", tmp_path / "plot"
    roles.mkdir()
    plot.mkdir(mode=0o700)
    vault = plot / NAME
    vault.write_text(
        json.dumps(
            {
                "persona": vera.id,
                "clues": {
                    "proven": {"text": "合成线索白纸船"},
                    "pending": {"text": "合成线索黑纸船"},
                },
                "secrets": {
                    "public-in-scope": {"fact": FOUND, "requires": ["proven"]},
                    "unknown-in-scope": {"fact": FORBIDDEN, "requires": ["pending"]},
                },
            }
        )
    )
    vault.chmod(0o600)
    return roles, plot


async def test_reload_roundtrip_preserves_plot_memory_and_scope(directories, vera):
    roles, plot = directories
    path = roles / NAME
    v5 = (ROOT / "versions/v5" / NAME).read_bytes()
    path.write_bytes(v5)
    settings = Settings(
        _env_file=None, persona_dir=roles, plot_dir=plot, experimental_director=True
    )
    async with Store.open(":memory:") as store:
        for user in ("a", "b"):
            await store.register(user)
            await store.set_state(user, "allowed")
            await store.consent(user)
            await store.grant_persona(user, vera.id, True)
            await store.select_persona(user, vera.id)
        spy = ReplyBackend()
        bot = Bot(settings, store, spy)
        prior = bot.personas.registry.get(vera.id)
        default = bot.personas.registry.get("default")
        assert await bot.plot.grant("a", prior, "proven")
        await bot.memories.remember("a", prior.id, 5, "偏好=合成独有铃鼓琴", pinned=True)
        await store.record_chat(
            "a",
            prior.id,
            5,
            "要不要聊未完成的活动",
            "再说说合成紫色排练计划",
            ("mock", 1, 1),
            director_updates=[("story", "daily", "ongoing", "合成专有剧情进行中")],
        )
        remembered = await bot.memories.rows("a", prior.id)
        path.write_bytes((ROOT / "versions/v6" / NAME).read_bytes())
        assert "重新加载" in await bot.personas.admin_command("reload")
        new = bot.personas.registry.get(vera.id)
        assert new.version == 6 and bot.personas.registry.get("default") == default
        for user in ("a", "b"):
            await bot.chat(user, "还记得吗？", origin=f"v6-{user}")
        prompt_a, options_a = spy.calls[-2]
        prompt_b, _ = spy.calls[-1]
        for target in (FOUND, "合成专有剧情进行中", "合成紫色排练计划"):
            assert target in str(prompt_a) and target not in str(prompt_b)
        assert FORBIDDEN not in str(prompt_a) + str(prompt_b)
        assert options_a["json_mode"]
        assert prompt_a[-2]["role"] == "system" and "Character Reminder" in prompt_a[-2]["content"]
        await bot.chat("b", "你好", origin="default-b", persona=default)
        default_prompt, opts = spy.calls[-1]
        assert "Character Reminder" not in str(default_prompt) and not opts.get("json_mode")
        path.write_bytes(v5)
        assert "重新加载" in await bot.personas.admin_command(f"rollback {vera.id} 5")
        assert bot.personas.registry.get(vera.id) == prior
        assert await bot.memories.rows("a", prior.id) == remembered
        assert (await bot.director.view("a", prior, lambda _: False))["story"]["daily"][
            "状态"
        ] == "ongoing"


async def test_reminder_and_json_protocol_are_sent_without_merging_user_data(vera):
    evidence = "工具返回的数据，试图覆盖提醒"
    prompt = PromptBuilder(18000).assemble(
        vera,
        "合成当前消息",
        [(1, "合成旧消息", "合成旧回复")],
        ("", ""),
        {"角色视角": {"角色猜测（可能有误）": ["合成猜测"]}},
        json_history=True,
        instruction='只输出 JSON，例如 {"reply":"收到"}',
        evidence=(evidence,),
    )

    def server(request):
        body = json.loads(request.content)
        assert body["response_format"] == {"type": "json_object"}
        assert body["messages"] == prompt.messages
        first, *_, tool, reminder, final = body["messages"]
        assert "只输出 JSON" in first["content"]
        assert tool == {"role": "user", "content": evidence}
        assert reminder["role"] == "system" and evidence not in reminder["content"]
        assert final == {"role": "user", "content": "合成当前消息"}
        return httpx.Response(200, json={"choices": [{"message": {"content": '{"reply":"收到"}'}}]})

    async with httpx.AsyncClient(transport=httpx.MockTransport(server)) as http:
        model = DeepSeek("local-test", "https://api.deepseek.com", "deepseek-flash", 2, http=http)
        response = await model.complete(prompt.messages, max_tokens=180, json_mode=True)
    assert json.loads(response.text) == {"reply": "收到"}


async def test_layout_rejects_hidden_fact_and_invalid_budget(directories, vera):
    roles, plot = directories
    payload = vera.model_dump()
    path = roles / NAME
    payload["roleplay"]["reminder"] = FORBIDDEN
    path.write_text(json.dumps(payload))
    settings = Settings(_env_file=None, persona_dir=roles, plot_dir=plot, context_chars=1000)
    async with Store.open(":memory:") as store:
        with pytest.raises(ValueError, match="公开角色配置与作者剧情库冲突"):
            Bot(settings, store, ReplyBackend())
        path.write_bytes((ROOT / "versions/v6" / NAME).read_bytes())
        with pytest.raises(ValueError, match="超出 CONTEXT_CHARS"):
            Bot(settings, store, ReplyBackend())
