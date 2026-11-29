import json

from test_bot import Harness

from bigfatfish.model import Completion
from bigfatfish.persona.config import Persona
from bigfatfish.store import Store


async def test_narrative_is_optional_scoped_and_updates_only_on_cadence(tmp_path):
    role = Persona(id="test-narrative", name="临时", state_mode="narrative")
    valid_text = "我有点高兴但也有困惑"
    async with Store.open(tmp_path / "db") as store:
        app = Harness(store, narrative_interval=3)
        a = await app.approve_and_consent("a")
        b = await app.approve_and_consent("b")
        calls = []

        async def model(messages, *, max_tokens, json_mode=False):
            calls.append((json_mode, messages))
            if json_mode:
                text = messages[-1]["content"]
                quote = valid_text if text == valid_text else "没出现的引用"
                return Completion(
                    json.dumps(
                        {"reply": "明白", "note": {"quote": quote, "affect": "愿意慢一点听"}}
                    )
                )
            return Completion("普通回复")

        app.model.complete = model
        for text in ("第一条", "第二条", valid_text, "第四条", "第五条", "第六条"):
            await app.bot.chat(a, text, persona=role)
        assert [mode for mode, _ in calls] == [False, False, True, False, False, True]
        assert "愿意慢一点听" in str(calls[3][1])
        assert await store.narrative(b, role.id) is None
        row = await store.narrative(a, role.id)
        assert "愿意慢一点听" in row[1]
        assert not await store.persona_state(a, role.id)
        assert await store._rows("SELECT last_turn,evidence_turn FROM narrative_state") == [(6, 3)]
        await store.reset(a, persona_id=role.id)
        assert await store.narrative(a, role.id) is None


async def test_context_mode_ignores_configured_numerical_rules(tmp_path):
    role = Persona.model_validate(
        {
            "id": "context-role",
            "name": "临时",
            "state_mode": "context",
            "emotion": {
                "types": ["平静", "高兴"],
                "triggers": [{"phrases": ["验收触发"], "emotion": "高兴", "intensity": 20}],
            },
        }
    )
    async with Store.open(tmp_path / "db") as store:
        app = Harness(store)
        a = await app.approve_and_consent("a")
        await app.bot.chat(a, "验收触发", persona=role)
        assert await store.persona_state(a, role.id) is None
        assert "情绪强度" not in str(app.model.calls[-1])
        assert role.model_copy(update={"state_mode": None}).selected_state_mode == "rules"
