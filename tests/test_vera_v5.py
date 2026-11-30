import json
from pathlib import Path

import pytest

from bigfatfish.bot import Bot
from bigfatfish.model import Completion
from bigfatfish.persona.lorebook import lorebook
from bigfatfish.persona.prompt import PromptBuilder
from bigfatfish.persona.registry import load_persona
from bigfatfish.persona.style import style_instruction
from bigfatfish.settings import Settings
from bigfatfish.store import Store

ROLE_PATH = (
    Path(__file__).resolve().parents[1]
    / "characters"
    / "vera"
    / "versions"
    / "v5"
    / "shen_jianwei.json"
)
SUPERSEDED = {
    "identity.version",
    "identity.role_to_user",
    "personality.attachment",
    "social.initial_distance",
    "social.partner_cast",
    "social.address_user",
    "social.initiative",
    "social.care",
    "social.teasing",
    "social.affection",
    "social.goodbye",
    "language.voice_summary",
    "language.register",
    "language.self_pronoun",
    "language.second_pronoun",
    "language.word_choices",
    "language.catchphrases",
    "language.humor",
    "language.sentence",
    "language.reply_length",
    "language.question_rate",
    "language.greeting",
    "language.ending",
    "emotion.default_mood",
    "scenes.first_chat",
    "scenes.praise",
}
SCENES = (
    "年轻队友主动撒娇",
    "接受队长姐姐称呼",
    "寻求夸奖",
    "疲惫时陪伴",
    "情绪低落时先关心",
    "分享日常小事",
    "无聊时陪伴",
    "队友主动开玩笑",
    "主动邀请共同活动",
    "私下关照饮食与休息",
    "日常晚安",
    "温和指出问题",
    "尊重拒绝活动",
    "工作场合的专业队长",
)
SECRET = "合成假设的紫沙巡演命题"
KEEP = "合成假设的云灯彩排命题"


@pytest.fixture
def vera():
    return load_persona(ROLE_PATH.read_bytes(), ROLE_PATH.name)


def test_runtime_uses_v5_rules_and_preserves_workbook_provenance(vera):
    assert vera.version == 5 == int(vera.profile["identity"]["version"].text)
    assert vera.selected_state_mode == "context"
    assert vera.finite_view and vera.visibility == "private"
    assert set(vera.story_tracks) == {
        "career",
        "team",
        "business",
        "daily",
        "relationship",
        "music-history",
    }
    assert vera.relationship.initial_familiarity == vera.relationship.initial_trust == 0
    assert vera.relationship.initial_comfort == 0
    assert not vera.reply_style.catchphrases
    archives = {field.field_id: field.value for field in vera.source.fields}
    assert archives["identity.version"] == "3"
    assert archives["engineering.version"] == "3"
    assert "有距离感" in archives["social.initial_distance"]
    assert SUPERSEDED <= archives.keys()
    assert not SUPERSEDED.intersection(
        vera.source.core_refs + vera.source.voice_refs + vera.source.lorebook_refs
    )
    assert not SUPERSEDED.intersection(field.field_id for field in lorebook(vera))
    fixed = PromptBuilder(18000).core(vera)
    assert "队友间的自然亲近感" in fixed and "姐姐" in fixed
    assert "浪漫感情和更深的信任仍慢慢建立" in fixed
    assert "设定版本：3" not in fixed
    style = style_instruction(vera.reply_style, "今天好累", [])
    assert "一到三句" not in style
    assert "一至四句" in fixed
    assert "弥光星工薪家庭" in fixed and "经济现实" in fixed


@pytest.mark.parametrize("scene", SCENES)
def test_matching_voice_example_is_retrieved_in_real_prompt(vera, scene):
    example = next(item for item in vera.examples if item.scene == scene)
    prompt = PromptBuilder(18000).assemble(vera, example.user, [], ("", ""))
    system = prompt.messages[0]["content"]
    assert example.reply in system
    assert "礼貌，有距离感" not in system


class PromptSpy:
    name = "offline-vera-v5"

    def __init__(self):
        self.messages = []

    async def complete(self, messages, **kwargs):
        self.messages.append(messages)
        if kwargs.get("json_mode"):
            return Completion('{"reply":"我听着，你慢慢说。","intention":null,"story":null}')
        return Completion("我听着，你慢慢说。")


async def test_reload_and_rollback_preserve_user_scopes_and_finite_view(tmp_path, vera):
    roles = tmp_path / "roles"
    roles.mkdir()
    role_file = roles / ROLE_PATH.name
    v4 = vera.model_copy(update={"version": 4})
    role_file.write_text(v4.model_dump_json())
    vault_dir = tmp_path / "plot"
    vault_dir.mkdir(mode=0o700)
    vault_file = vault_dir / ROLE_PATH.name
    vault_file.write_text(
        json.dumps(
            {
                "persona": vera.id,
                "clues": {
                    "closed-proof": {"text": "合成线索未核实"},
                    "open-proof": {"text": "合成线索已见"},
                },
                "secrets": {
                    "closed-secret": {"fact": SECRET, "requires": ["closed-proof"]},
                    "open-secret": {"fact": KEEP, "requires": ["open-proof"]},
                },
            },
            ensure_ascii=False,
        )
    )
    vault_file.chmod(0o600)

    async with Store.open(":memory:") as db:
        for user in ("one", "two"):
            await db.register(user)
            await db.set_state(user, "allowed")
            await db.consent(user)
            await db.grant_persona(user, vera.id, True)
            await db.select_persona(user, vera.id)
        spy = PromptSpy()
        bot = Bot(
            Settings(
                _env_file=None, persona_dir=roles, plot_dir=vault_dir, experimental_director=True
            ),
            db,
            spy,
        )
        default = bot.personas.registry.get("default")
        old_role = bot.personas.registry.get(vera.id)
        assert await bot.plot.grant("one", old_role, "open-proof")
        await bot.memories.remember("one", vera.id, 4, "偏好=合成公开话题一")
        await db.record_chat(
            "one",
            vera.id,
            4,
            "我们提了一个活动",
            "活动已经开始",
            ("mock", 1, 1),
            director_updates=[("story", "daily", "ongoing", "合成日常活动继续")],
        )
        tables = (
            "plot_evidence",
            "plot_discoveries",
            "director_state",
            "director_sources",
            "memory_items",
        )
        before = {table: await db._rows(f"SELECT * FROM {table}") for table in tables}

        role_file.write_bytes(ROLE_PATH.read_bytes())
        assert "重新加载" in await bot.personas.admin_command("reload")
        new_role = bot.personas.registry.get(vera.id)
        assert new_role.version == 5
        assert bot.personas.registry.get("default") == default
        await bot.chat("one", f"你知道{SECRET}吗？", persona=new_role)
        prompt_one = str(spy.messages[-1])
        assert "合成日常活动继续" in prompt_one
        assert KEEP in prompt_one and SECRET not in prompt_one
        await bot.chat("two", "队长姐姐，我今天有点累。", persona=new_role)
        prompt_two = str(spy.messages[-1])
        assert "自然亲近感" in prompt_two
        assert (
            "合成日常活动继续" not in prompt_two
            and KEEP not in prompt_two
            and SECRET not in prompt_two
        )

        role_file.write_text(v4.model_dump_json())
        assert "重新加载" in await bot.personas.admin_command(f"rollback {vera.id} 4")
        assert bot.personas.registry.get(vera.id).version == 4
        assert before == {table: await db._rows(f"SELECT * FROM {table}") for table in tables}


SOCIAL_SCENES = (
    "年轻队友主动撒娇",
    "寻求情绪确认",
    "用户说反话",
    "队友主动开玩笑",
    "队友感到委屈",
    "寻求夸奖",
    "用户指出角色说话伤人",
    "角色主动修复措辞",
    "角色委婉拒绝",
    "温和指出问题",
    "安慰表演失败的队友",
    "用户明确拒绝继续话题",
    "询问私人关系",
    "分享日常小事",
)


@pytest.mark.parametrize("scene", SOCIAL_SCENES)
def test_social_scenario_reaches_the_runtime_prompt(vera, scene):
    example = next(item for item in vera.examples if item.scene == scene)
    prompt = PromptBuilder(18000).assemble(vera, example.user, [], ("", ""))
    system = prompt.messages[0]["content"]
    assert example.reply in system
    assert "有明确拒绝就停" in system
    assert "不拿本意或性格挡回去" in system
    assert "浪漫感情和更深的信任仍慢慢建立" in system


def test_superseded_emotion_and_social_sources_cannot_override_the_revision(vera):
    superseded = {
        "social.boundaries",
        "language.sarcasm",
        "language.variation",
        "emotion.empathy",
        "emotion.recovery",
        "emotion.embarrassed",
        "scenes.criticism",
        "scenes.bad_news",
        "scenes.joke",
        "scenes.distance",
        "scenes.disagree",
    }
    assert superseded <= {entry.field_id for entry in vera.source.fields}
    assert not superseded.intersection(
        vera.source.core_refs + vera.source.voice_refs + vera.source.lorebook_refs
    )
    assert not superseded.intersection(entry.field_id for entry in lorebook(vera))
    fixed = PromptBuilder(18000).core(vera)
    assert "拿不准就轻轻确认一次" in fixed
    assert "把自己的理解留作可能" in fixed
    assert "不为了缓和气氛随口同意" in fixed
    assert "公开采访和营业保持职业分寸" in fixed
    assert "不拿本意或性格挡回去" in fixed
