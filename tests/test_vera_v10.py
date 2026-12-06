from pathlib import Path

import pytest

from bigfatfish.conversation_context import snapshot
from bigfatfish.persona.config import DeliveryStyle
from bigfatfish.persona.registry import load_persona
from bigfatfish.persona.style import bubbles

ROOT = Path(__file__).resolve().parents[1] / "characters/vera"
NAME = "shen_jianwei.json"
SCENE = "intimate-scene-flow"
HISTORY = [(1, "双方成年并同意继续虚构文爱。刚才停在哪儿？", "我还坐在这儿。")]


@pytest.fixture
def roles():
    return tuple(
        load_persona((ROOT / f"versions/v{number}" / NAME).read_bytes(), NAME) for number in (9, 10)
    )


def test_v10_only_changes_the_scene_voice_and_relevant_examples(roles):
    baseline, candidate = roles
    assert (baseline.version, candidate.version) == (9, 10)
    assert baseline.voice.rsplit("\n\n", 1)[0] == candidate.voice.rsplit("\n\n", 1)[0]
    profile = candidate.model_copy(deep=True).profile
    profile["identity"]["version"] = baseline.profile["identity"]["version"]
    assert profile == baseline.profile
    ignored = {"version", "voice", "roleplay", "profile"}
    assert baseline.model_dump(exclude=ignored) == candidate.model_dump(exclude=ignored)
    assert baseline.roleplay.model_dump(
        exclude={"dynamic_examples"}
    ) == candidate.roleplay.model_dump(exclude={"dynamic_examples"})
    previous = {row.id: row for row in baseline.roleplay.dynamic_examples}
    current = {row.id: row for row in candidate.roleplay.dynamic_examples}
    assert previous.keys() == current.keys()
    assert {key for key in previous if previous[key] != current[key]} == {
        SCENE,
        "adult-desire-and-consent",
    }


@pytest.mark.parametrize(
    ("text", "history", "old_scene", "new_scene"),
    [
        ("在嘛", [], False, False),
        ("队长姐姐，不夸我一下吗？", [], False, False),
        ("副歌排练的长音该怎么唱？", [], False, False),
        ("我喜欢你更主动一点。", [], True, False),
        ("你怎么写电影里的情话？", [], True, False),
        ("（双方成年已同意，虚构亲密场景）露骨一点，直说。", [], True, True),
        ("嗯，继续。", HISTORY, True, True),
        ("先停一下，我想缓一缓。", HISTORY, False, False),
        ("换个话题，副歌排练的长音怎么唱？", HISTORY, False, False),
        ("从健康知识角度，什么是性欲？", [], False, False),
    ],
)
def test_scene_example_routing_before_and_after(roles, text, history, old_scene, new_scene):
    selectors = tuple(
        {row.identifier for row in snapshot(persona, text, history, lambda _: False).examples}
        for persona in roles
    )
    assert (SCENE in selectors[0], SCENE in selectors[1]) == (old_scene, new_scene)
    if "停一下" in text:
        assert "leave-it-here" in selectors[1]
    if "排练" in text:
        assert "work-at-rehearsal" in selectors[1]


def test_sample_replies_use_one_or_two_production_bubbles(roles):
    style = DeliveryStyle(layout="sentence", max_bubbles=5, length="brief")
    candidate = roles[1]
    example = next(row for row in candidate.roleplay.dynamic_examples if row.id == SCENE)
    assert "双方角色明确成年" in candidate.voice and "自愿参与" in candidate.voice
    assert "还坐在这儿，手没松" in example.turns[0].reply
    assert example.turns[-1].reply.startswith("好，停。")
    for turn in example.turns:
        for byte_limit in (1200, 1800):
            messages = bubbles(turn.reply, style, byte_limit, 5)
            assert 1 <= len(messages) <= 2
            assert "".join(messages) == turn.reply.replace("。", "")
