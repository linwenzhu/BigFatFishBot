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


async def test_config_revision_preserves_valid_state_and_clears_removed_mood(tmp_path):
    configs = tmp_path / "roles"
    configs.mkdir()
    path = configs / "role.json"
    raw = {
        "id": "versioned",
        "version": 1,
        "name": "临时",
        "emotion": {
            "types": ["平静", "专注"],
            "triggers": [{"phrases": ["转入专注"], "emotion": "专注", "intensity": 20}],
        },
    }
    path.write_text(json.dumps(raw))
    async with Store.open(tmp_path / "db") as store:
        app = Harness(store, persona_dir=configs)
        user = await app.approve_and_consent("a")
        await app.send("a", "/persona versioned")
        await app.send("a", "转入专注")
        raw["version"] = 2
        raw["voice"] = "风格更新"
        path.write_text(json.dumps(raw))
        assert "已重新加载" in await app.send("owner", "/persona-admin reload")
        await app.send("a", "普通问答")
        version, state = await store.persona_state(user, "versioned")
        assert version == 2 and PersonaState.model_validate_json(state).emotion.mood == "专注"
        raw["version"] = 3
        raw["state_mode"] = "rules"
        del raw["emotion"]
        path.write_text(json.dumps(raw))
        assert "已重新加载" in await app.send("owner", "/persona-admin reload")
        await app.send("a", "重新读取")
        version, state = await store.persona_state(user, "versioned")
        assert version == 3 and PersonaState.model_validate_json(state).emotion.mood == "平静"


async def test_empty_provider_json_falls_back_to_guarded_plain_reply(tmp_path):
    from bigfatfish.model import EmptyCompletion

    configs = tmp_path / "fixture"
    configs.mkdir()
    (configs / "role.json").write_text(
        json.dumps(
            {
                "id": "hybrid",
                "name": "临时",
                "emotion": {
                    "types": ["平静", "喜悦"],
                    "triggers": [
                        {
                            "event": "good_news",
                            "phrases": ["好消息"],
                            "emotion": "喜悦",
                            "intensity": 30,
                        },
                    ],
                },
            }
        )
    )
    async with Store.open(tmp_path / "db") as store:
        app = Harness(store, persona_dir=configs)
        user = await app.approve_and_consent("a")
        await app.send("a", "/persona hybrid")
        kinds = []

        async def model(messages, *, max_tokens, json_mode=False):
            kinds.append(json_mode)
            if json_mode:
                raise EmptyCompletion("empty_completion")
            assert "JSON 对象" not in messages[0]["content"]
            return Completion("普通回复。", 16, 8)

        app.model.complete = model
        assert await app.send("a", "我今天做完了一件事。") == "普通回复。"
        assert kinds == [True, False]
        _, state = await store.persona_state(user, "hybrid")
        assert PersonaState.model_validate_json(state).emotion.mood == "平静"
        assert await store._rows("SELECT requests FROM model_daily WHERE scope='global'") == [(2,)]
