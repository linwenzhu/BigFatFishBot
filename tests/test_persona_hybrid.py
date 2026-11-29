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
