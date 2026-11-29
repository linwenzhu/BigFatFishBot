from test_bot import Harness

from bigfatfish.persona.config import EmotionRules
from bigfatfish.persona.state import EmotionEngine, PersonaState
from bigfatfish.store import Store


def test_emotion_step_bound_exact_trigger_hold_and_recovery():
    rules = EmotionRules.model_validate(
        {
            "types": ["平静", "自定义情绪"],
            "max_step": 20,
            "hold_seconds": 10,
            "recovery_seconds": 40,
            "triggers": [{"phrases": ["明确触发"], "emotion": "自定义情绪", "intensity": 100}],
        }
    )
    engine = EmotionEngine(rules)
    assert engine.advance(None, "不用明确触发", 0).mood == "平静"
    activated = engine.advance(None, "明确触发！", 0)
    assert activated.mood == "自定义情绪" and activated.intensity == 20
    assert engine.effective(activated, 5).intensity == 20
    retained = engine.advance(activated, "无关对话", 20)
    assert retained == activated
    assert engine.effective(retained, 30).intensity == 10
    assert engine.effective(retained, 50).mood == "平静"


async def test_emotion_state_isolates_and_ignores_model_failure(tmp_path):
    async with Store.open(tmp_path / "db") as store:
        app = Harness(store, persona_test_mode=True)
        user = await app.approve_and_consent("a")
        other = await app.approve_and_consent("b")
        for sender in ("a", "b"):
            await app.send(sender, "/persona test-brief")
        await app.send("a", "测试进入专注")
        assert any("专注" in msg["content"] for msg in app.model.calls[-1][1:])
        version, state = await store.persona_state(user, "test-brief")
        assert version == 1 and PersonaState.model_validate_json(state).emotion.mood == "专注"
        await app.send("b", "fail")
        assert await store.persona_state(other, "test-brief") is None
        await app.send("a", "/persona test-story")
        await app.send("a", "普通消息")
        _, story_state = await store.persona_state(user, "test-story")
        assert PersonaState.model_validate_json(story_state).emotion.mood == "平静"
