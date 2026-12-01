import json
from itertools import count
from pathlib import Path

from test_bot import Harness

from bigfatfish.persona.config import Persona
from bigfatfish.persona.prompt import PromptBuilder
from bigfatfish.persona.style import bubbles, shape_reply
from bigfatfish.store import Store

ROOT = Path(__file__).resolve().parents[1]
TAFFY = ROOT / "characters/taffy/ace_taffy.json"
VERA = ROOT / "characters/vera/shen_jianwei.json"


def test_taffy_card_and_reply_style():
    role = Persona.model_validate_json(TAFFY.read_bytes())
    assert role.visibility == "private"
    assert role.context_profile == "layered" and role.selected_state_mode == "context"
    assert not role.finite_view and not role.story_tracks
    assert not role.tool_policy.auto_web
    assert role.roleplay is not None
    assert len(role.roleplay.fixed_examples) == 3
    assert all(len(item.turns) >= 2 for item in role.roleplay.fixed_examples)
    assert len(role.roleplay.dynamic_examples) == 20
    assert all(
        item.origin == "synthetic"
        for item in role.roleplay.fixed_examples + role.roleplay.dynamic_examples
    )
    prior = [(1, "我刚才试了一种夜宵煮面法。", "说说怎么弄的？")]
    result = PromptBuilder(18000).assemble(role, "诶", prior, ("", ""), {})
    system = result.messages[0]["content"]
    for name in ("Character", "Relationship", "Scenario", "Voice", "Dialogue Examples"):
        assert name in system
    assert "synthetic" in system
    assert "不属于本会话、记忆或正典" in system
    assert any(x.source.endswith("night-snack") and x.included for x in result.trace)
    assert all(
        not item.clipped
        for item in result.trace
        if item.layer in {"Character", "Relationship", "Scenario", "Voice", "Character Reminder"}
    )
    assert result.messages[-2]["role"] == "system"
    assert "Character Reminder" in result.messages[-2]["content"]
    assert result.messages[-1] == {"role": "user", "content": "诶"}
    lore = PromptBuilder(18000).assemble(role, "你那个时光机设定里怎么穿越的？", [], ("", ""), {})
    assert "王牌发明家、来自过去" in lore.messages[0]["content"]

    reply = "(￣▽￣) 等、等一下喵 🐾\n是刚才那个啊。\n\n塔菲又想到个玩法。"
    assert shape_reply(reply, role.reply_style, "诶", prior) == reply
    assert bubbles(reply, role.reply_style, 1800, 8) == [
        "(￣▽￣) 等、等一下喵 🐾\n是刚才那个啊。",
        "塔菲又想到个玩法。",
    ]


async def test_taffy_permissions_isolation_tools_and_rollback(tmp_path):
    personas, private = (tmp_path / name for name in ("personas", "private"))
    personas.mkdir()
    private.mkdir(mode=0o700)
    card = personas / TAFFY.name
    original = TAFFY.read_bytes()
    card.write_bytes(original)
    config = {
        "persona_dir": personas,
        "plot_dir": private,
        "experimental_director": True,
        "agent_tools_enabled": True,
    }
    path = tmp_path / "db"
    async with Store.open(path) as db:
        app = Harness(db, **config)
        default = app.bot.personas.registry.get("default")
        # A matching vault is a misconfiguration. The reload fails and preserves the live card.
        vault = private / TAFFY.name
        vault.write_text("broken")
        assert "重载失败" in await app.send("owner", "/persona-admin reload")
        vault.unlink()
        parsed_vera = Persona.model_validate_json(VERA.read_bytes())
        # The actual VERA card retains its pre-existing requirements and trusted layout.
        assert parsed_vera.finite_view and parsed_vera.story_tracks
        assert parsed_vera.roleplay is not None
        assert all(
            example.origin is None
            for example in parsed_vera.roleplay.fixed_examples
            + parsed_vera.roleplay.dynamic_examples
        )

        first = await app.approve_and_consent("friend")
        second = await app.approve_and_consent("friend", account="two")
        assert "ace_taffy" not in await app.send("friend", "/personas")
        assert "不可用" in await app.send("friend", "/persona ace_taffy")
        assert "管理员" in await app.send("friend", f"/persona-admin grant ace_taffy {first}")
        await app.send("friend", "默认隔离样本糖芋头")
        for scope in (first, second):
            assert "权限已更新" in await app.send(
                "owner", f"/persona-admin grant ace_taffy {scope}"
            )
        for account in ("one", "two"):
            assert "已切换" in await app.send("friend", "/persona ace_taffy", account=account)
        assert "非官方 AI" in await app.send("friend", "/persona info")
        await app.send("friend", "/remember 钥匙=蓝柚星")
        await app.send("friend", "角色隔离样本紫花盆")
        assert "蓝柚星" in await app.send("friend", "/memories")
        assert "蓝柚星" not in await app.send("friend", "/memories", account="two")
        await app.send("friend", "刚才的角色聊天是什么？", account="two")
        assert "紫花盆" not in str(app.model.calls[-1])
        await app.send("friend", "我那把钥匙是什么？")
        packet = str(app.model.calls[-1])
        assert "蓝柚星" in packet and "紫花盆" in packet
        assert "糖芋头" not in packet and "角色意图与剧情" not in packet
        assert "25" == await app.send("friend", "/calc 5^2")
        assert "没有可以撤回" in await app.send("friend", "/plot retract")
        assert "已切换" in await app.send("friend", "/persona default")
        assert "蓝柚星" not in await app.send("friend", "/memories")
        await app.send("friend", "默认有什么历史？")
        assert "糖芋头" in str(app.model.calls[-1]) and "紫花盆" not in str(app.model.calls[-1])
        assert "Character Reminder" not in str(app.model.calls[-1])
        await app.send("friend", "/persona ace_taffy")

        modified = json.loads(original)
        modified["description"] = "版本测试"
        card.write_text(json.dumps(modified))
        assert "需要提高版本号" in await app.send("owner", "/persona-admin reload")
        modified["version"] = 2
        card.write_text(json.dumps(modified))
        assert "已重新加载" in await app.send("owner", "/persona-admin reload")
        assert "配置版本 2" in await app.send("friend", "/persona info")
        card.write_bytes(original)
        assert "已重新加载" in await app.send("owner", "/persona-admin rollback ace_taffy 1")
        assert "配置版本 1" in await app.send("friend", "/persona info")
        assert "已禁用" in await app.send("owner", "/persona-admin disable ace_taffy")
        assert "default" in await app.send("friend", "/persona")
        assert "已启用" in await app.send("owner", "/persona-admin enable ace_taffy")
        assert app.bot.personas.registry.get("default") == default
        assert "ace_taffy" in await app.send("friend", "/persona")
        assert any(
            "紫花盆" in row[1] for row in await db.history(first, 10, persona_id="ace_taffy")
        )

    async with Store.open(path) as reopened:
        app = Harness(reopened, **config)
        app.ids = count(1000)
        assert "ace_taffy" in await app.send("friend", "/persona")
        assert "蓝柚星" in await app.send("friend", "/memories")
        assert "权限已更新" in await app.send("owner", f"/persona-admin revoke ace_taffy {second}")
        assert "default" in await app.send("friend", "/persona", account="two")
        assert "ace_taffy" in await app.send("friend", "/persona")
        await app.send("friend", "/forget")
        assert not await reopened.history(first, 10, persona_id="ace_taffy")
        assert not await app.bot.memories.rows(first, "ace_taffy")
        assert await reopened.history(second, 10, persona_id="ace_taffy")
