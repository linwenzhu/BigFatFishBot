import json

from test_bot import Harness

from bigfatfish.model import Completion
from bigfatfish.persona.config import EmotionRules
from bigfatfish.persona.dialogue import interpret
from bigfatfish.persona.state import EmotionEngine, PersonaState
from bigfatfish.store import Store


def result(evidence, confidence=0.9):
    return json.dumps(
        {
            "reply": "替你高兴。",
            "interaction": {
                "event": "good_news",
                "evidence": evidence,
                "confidence": confidence,
                "intensity": 100,
                "secondary": "好奇",
            },
        },
        ensure_ascii=False,
    )


def test_hybrid_validates_evidence_and_binds_limits_and_decay():
    text = "今天终于拿到展出的名额了"
    assert interpret(result("没在消息出现"), text, {"good_news"})[1] is None
    assert interpret(result(text, 0.6), text, {"good_news"})[1] is None
    assert interpret(result(text), text, {"conflict"})[1] is None
    _, hint = interpret(result(text), text, {"good_news"})
    engine = EmotionEngine(
        EmotionRules.model_validate(
            {
                "types": ["平静", "喜悦", "好奇"],
                "hold_seconds": 10,
                "recovery_seconds": 30,
                "triggers": [
                    {
                        "phrases": ["好消息"],
                        "event": "good_news",
                        "emotion": "喜悦",
                        "intensity": 90,
                    }
                ],
            }
        )
    )
    mood = engine.suggest(engine.effective(None, 100), hint, 100)
    assert mood.mood == "喜悦" and mood.intensity == 25 and mood.secondary == "好奇"
    assert engine.suggest(mood, hint, 103) == mood
    assert engine.effective(mood, 140).mood == "平静"
    assert text not in mood.model_dump_json()


async def test_bot_generates_reply_and_suggestion_in_one_request(tmp_path):
    configs = tmp_path / "personas"
    configs.mkdir()
    (configs / "role.json").write_text(
        json.dumps(
            {
                "id": "hybrid",
                "name": "临时夹具",
                "emotion": {
                    "types": ["平静", "喜悦", "好奇"],
                    "triggers": [
                        {
                            "phrases": ["好消息"],
                            "event": "good_news",
                            "emotion": "喜悦",
                            "intensity": 50,
                        }
                    ],
                },
            },
            ensure_ascii=False,
        )
    )
    async with Store.open(tmp_path / "db") as store:
        app = Harness(store, persona_dir=configs)
        user = await app.approve_and_consent("a")
        await app.send("a", "/persona hybrid")
        calls = []

        async def model(messages, *, max_tokens, json_mode):
            assert json_mode and "结构化" not in messages[-1]["content"]
            calls.append(messages)
            return Completion(result(messages[-1]["content"]), 18, 12)

        app.model.complete = model
        assert await app.send("a", "今天终于拿到展出的名额了") == "替你高兴。"
        assert len(calls) == 1
        _, raw = await store.persona_state(user, "hybrid")
        assert PersonaState.model_validate_json(raw).emotion.trigger == "good_news"
        assert await store.usage(user) == (1, 18, 12)


def test_relationship_meaningful_events_distinct_and_revision():
    from bigfatfish.persona.config import RelationshipRules
    from bigfatfish.persona.dialogue import Interaction
    from bigfatfish.persona.state import RelationshipEngine

    rules = RelationshipRules.model_validate(
        {
            "initial": "初识",
            "stages": ["初识", "协作"],
            "events": [
                {
                    "id": "team",
                    "event": "agreement",
                    "from_stage": "初识",
                    "to_stage": "协作",
                    "trust_delta": 5,
                    "comfort_delta": 3,
                    "address": "队友",
                    "cooldown_seconds": 30,
                },
                {
                    "id": "distance",
                    "event": "boundary",
                    "from_stage": "协作",
                    "to_stage": "初识",
                    "comfort_delta": -4,
                    "cooldown_seconds": 30,
                },
            ],
        }
    )
    engine = RelationshipEngine(rules)
    state = engine.advance(
        None,
        "聊天一百次",
    )
    agreed = Interaction(event="agreement", evidence="明确同意合作", confidence=0.9)
    one = engine.suggest(state, agreed, "现在明确同意合作", 100)
    assert one.stage == "初识" and one.trust == 5
    assert engine.suggest(one, agreed, "现在明确同意合作", 200) == one
    assert engine.suggest(one, agreed, "这次明确同意合作", 101) == one
    assert engine.suggest(one, agreed, "假设我明确同意合作", 201) == one
    two = engine.suggest(one, agreed, "这次明确同意合作", 200)
    assert two.stage == "协作" and two.comfort == 6 and two.address == "队友"
    revised = RelationshipEngine(RelationshipRules()).advance(two, "普通问候")
    assert revised.stage == "初识" and revised.address is None and not revised.progress
