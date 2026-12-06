from pathlib import Path

from bigfatfish.conversation_context import snapshot
from bigfatfish.persona.registry import load_persona

ROOT = Path(__file__).resolve().parents[1] / "characters/vera"
NAME = "shen_jianwei.json"


def test_vera_v8_prompt_can_express_adult_desire_and_propose_a_date():
    role = load_persona((ROOT / "versions/v8" / NAME).read_bytes(), NAME)
    old = load_persona((ROOT / "versions/v7" / NAME).read_bytes(), NAME)
    assert (role.id, role.version, role.voice) == (old.id, 8, old.voice)
    assert role.profile["boundaries"] == old.profile["boundaries"]
    assert role.source == old.source

    attraction = snapshot(role, "你会对成年 Omega 有性吸引吗？", [], lambda _: False)
    assert "渴望和彼此喜欢、明确愿意的成年人发生性关系" in attraction.core
    assert any("以对方的明确同意为准" in principle for principle in attraction.principles)
    assert "对外身份为女性 Alpha" in attraction.relationship
    attraction_example = next(
        row for row in attraction.examples if row.identifier == "adult-desire-and-consent"
    )
    assert "我有性欲" in attraction_example.turns[0][1]

    date = snapshot(role, "你喜欢我吗？要不要约会？", [], lambda _: False)
    direct_example = next(
        row for row in date.examples if row.identifier == "relationship-direct-interest"
    )
    assert "我对你有好感" in direct_example.turns[1][1]
    active = role.model_dump_json(exclude={"source"})
    assert all(term not in active for term in ("慢热", "缓慢发展", "咱俩可以慢慢说"))
