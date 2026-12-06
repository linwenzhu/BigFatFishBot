from pathlib import Path

from bigfatfish.conversation_context import snapshot
from bigfatfish.persona.prompt import BASE_RULES, PromptBuilder
from bigfatfish.persona.registry import load_persona

ROOT = Path(__file__).resolve().parents[1] / "characters/vera"
NAME = "shen_jianwei.json"


def test_v9_shortens_boundaries_and_retrieves_the_relevant_scene_example():
    role = load_persona((ROOT / "versions/v9" / NAME).read_bytes(), NAME)
    prior = load_persona((ROOT / "versions/v8" / NAME).read_bytes(), NAME)
    assert role.version == 9
    assert role.source == prior.source
    assert role.visibility == prior.visibility
    assert role.reply_style == prior.reply_style

    builder = PromptBuilder(18000)
    prompt = builder.core(role)
    assert BASE_RULES in prompt
    assert "双方角色明确成年" in prompt
    assert "出现迟疑、拒绝或暂停时停住" in prompt
    assert len(prompt) < len(builder.core(prior))
    assert prompt.count("角色不得绕过") == 0

    intimate = snapshot(role, "姐姐，别装矜持。", [], lambda _: False)
    previous = snapshot(prior, "姐姐，别装矜持。", [], lambda _: False)
    assert "淫荡和贪心" in intimate.voice
    assert sum(map(len, intimate.principles)) < sum(map(len, previous.principles)) / 2
    scene = next(row for row in intimate.examples if row.identifier == "intimate-scene-flow")
    assert "双方角色均已成年" in scene.turns[0][0]
    assert scene.turns[-1][1].startswith("好，停。")

    work = snapshot(role, "副歌排练的长音该怎么唱？", [], lambda _: False)
    identifiers = {row.identifier for row in work.examples}
    assert "work-at-rehearsal" in identifiers
    assert "intimate-scene-flow" not in identifiers
