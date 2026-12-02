import json
from dataclasses import replace
from pathlib import Path

import pytest

from bigfatfish.agent.runtime import EvidenceTooLarge
from bigfatfish.bot import Bot
from bigfatfish.budget import ModelBudget
from bigfatfish.conversation import EngineManager, GenerationRequest, TurnLimits
from bigfatfish.conversation_budget import private_packet, used_history, within_limit
from bigfatfish.conversation_context import ConversationContext, snapshot
from bigfatfish.messages import Message
from bigfatfish.model import Completion
from bigfatfish.persona.config import Persona
from bigfatfish.persona.prompt import BASE_RULES
from bigfatfish.persona.taffy_skill import FILES, ROOT, load_skill, section
from bigfatfish.settings import Settings
from bigfatfish.sillytavern import (
    NativeComposeError,
    SillyTavernEngine,
    SillyTavernRuntime,
    skill_legacy,
)
from bigfatfish.store import Store

V2 = Path(__file__).resolve().parents[1] / "characters/taffy/v2/ace_taffy.json"


def role():
    return Persona.model_validate_json(V2.read_bytes())


def request_for(prompt="SC：游戏存档坏了。"):
    character = role()
    context = ConversationContext(
        snapshot(character, prompt, [], lambda _: False),
        ((141, "上一条弹幕", "收到了。"),),
        ((42, "用户确认", "偏好", "小游戏"),),
        ("工具证据：42",),
        '{"角色视角":["示例动态"]}',
        (),
        BASE_RULES,
        "",
        False,
        context_tokens=20_000,
    )
    return GenerationRequest(
        "scoped-case",
        character.id,
        2,
        "synthetic-turn",
        prompt,
        frozenset(),
        lambda _: pytest.fail("legacy generic prompt used for the Skill"),
        900,
        {},
        False,
        False,
        False,
        "chat",
        context=context,
        limits=TurnLimits(2, 40_000, 1000),
    )


def test_docs_are_integrity_checked_and_upstream_sections_are_projected():
    files = load_skill()
    manifest = json.loads((ROOT / "manifest.json").read_bytes())
    assert set(manifest["sha256"]) == set(files) == set(FILES)
    persona = role()
    packet = snapshot(persona, "SC：游戏怎么没存档？", [], lambda _: False)
    assert section(files, "persona.md", "## 核心设定") in packet.core
    assert section(files, "SKILL.md", "## 自称输出协议") in packet.voice
    assert "主播与观众" in packet.relationship and "熟悉网友" not in packet.relationship
    assert "工具" not in packet.scene_note
    assert "tools/source_refresh" not in str(packet)
    assert packet.skill == "ace-taffy@0.2.10"
    assert any(item.identifier == "official-profile" for item in packet.knowledge)
    binding = persona.skill.model_copy(update={"dynamic": False})
    static = snapshot(
        persona.model_copy(update={"skill": binding}), "SC：游戏", [], lambda _: False
    )
    assert not static.scene_note and static.voice == packet.voice
    corrected = snapshot(persona, "这句不像塔菲，喵太少了。", [], lambda _: False)
    assert "风格纠错" in corrected.scene_note and "更新 `persona.md`" not in corrected.scene_note


def test_packet_budgets_optional_private_rows_and_never_drops_evidence():
    request = request_for()
    context = replace(
        request.context,
        memory=((17, "user", "不可注入", "太长" * 1300), (18, "user", "可用", "试验短句")),
        context_tokens=17_000,
    )
    packet = private_packet(context, 120)
    assert "工具证据：42" in packet.text and "不可注入" not in packet.text
    assert packet.memory == (18,)
    messages, used = skill_legacy(replace(request, context=context), False)
    combined = "\n".join(row["content"] for row in messages)
    assert within_limit(messages, request, context.context_tokens)
    assert "主播与观众" in combined and "上一条弹幕" in combined
    assert used.memory == (18,) and used.history == (141,)
    assert used_history(context, messages, False) == (141,)
    with pytest.raises(EvidenceTooLarge):
        skill_legacy(replace(request, context=replace(context, evidence=("长" * 12_000,))), False)


class ProbeModel:
    name = "synthetic-flash"

    def __init__(self):
        self.calls = []

    async def complete(self, messages, **_):
        self.calls.append(messages)
        return Completion(
            "这下有节目了喵😉\n\n塔菲接到弹幕了喵！", 50, 19, model_version="verified-model"
        )


@pytest.mark.asyncio
async def test_native_circuit_opens_without_retrying_inflight_and_new_turn_uses_v2(
    caplog, monkeypatch
):
    runtime = SillyTavernRuntime("http://127.0.0.1:18109")

    async def unavailable():
        raise ValueError("PRIVATE_BROWSER_DETAIL")

    monkeypatch.setattr(runtime, "_get_browser", unavailable)
    settings = Settings(_env_file=None)
    model = ProbeModel()
    async with Store.open(":memory:") as store:
        budget = ModelBudget(store, model, settings)
        manager = EngineManager(
            {"ace_taffy": "sillytavern"},
            factories={"sillytavern": lambda *_: SillyTavernEngine(runtime)},
            native_status=runtime.status,
            shutdown=runtime.close,
        )
        for n in range(3):
            with pytest.raises(NativeComposeError):
                await manager.generate(replace(request_for(), turn_id=str(n)), budget)
        assert runtime.status()["state"] == "open"
        assert manager.selection("ace_taffy")["effective"] == "legacy"
        assert not model.calls and "PRIVATE_BROWSER_DETAIL" not in caplog.text
        result = await manager.generate(replace(request_for(), turn_id="later"), budget)
        assert len(model.calls) == 1 and "喵😉" in result.completion.text
        assert "主播与观众" in model.calls[0][0]["content"]
        assert manager.selection("ace_taffy")["version"]["model"] == "verified-model"
        assert manager.selection("ace_taffy")["version"]["skill"] == "ace-taffy@0.2.10"
        assert manager.selection("default")["effective"] == "legacy"
        await manager.close()


@pytest.mark.asyncio
async def test_same_skill_for_qq_and_wechat_with_distinct_memory_and_emojis(tmp_path):
    roles = tmp_path / "roles"
    roles.mkdir()
    (roles / "ace_taffy.json").write_bytes(V2.read_bytes())

    settings = Settings(_env_file=None, persona_dir=roles, agent_tools_enabled=False)
    observed = []
    for channel in ("qq", "ilink"):
        path = tmp_path / f"{channel}.sqlite3"
        sent = []

        async def response(text, part, target=sent):
            target.append((part, text))

        event = Message(
            channel=channel,
            account="test-binding",
            sender="viewer-01",
            message_id="m1",
            text="这次直播弹幕里的游戏代号呢？",
            reply=response,
        )
        model = ProbeModel()
        async with Store.open(path) as store:
            user = event.user
            await store.register(user)
            await store.set_state(user, "allowed")
            await store.consent(user)
            await store.grant_persona(user, "ace_taffy", True)
            await store.select_persona(user, "ace_taffy")
            bot = Bot(settings, store, model)
            await bot.memories.remember(
                user, "ace_taffy", 2, f"用户游戏代号：{channel}marker", pinned=True
            )
            await bot.handle([event])
            assert [text for _, text in sent] == ["这下有节目了喵😉", "塔菲接到弹幕了喵！"]
            assert len(model.calls) == 1
            messages = "\n".join(row["content"] for row in model.calls[0])
            assert f"{channel}marker" in messages and "主播与观众" in messages
            assert (await store.history(user, 1, persona_id="ace_taffy"))[0][2].endswith("喵！")
            assert "喵😉" in (await store.history(user, 1, persona_id="ace_taffy"))[0][2]
            observed.append((user, messages))
    assert observed[0][0] != observed[1][0]
    assert "ilinkmarker" not in observed[0][1] and "qqmarker" not in observed[1][1]


@pytest.mark.asyncio
async def test_http_health_verifies_pinned_body_and_recovers(monkeypatch):
    import hashlib

    import httpx

    import bigfatfish.sillytavern as module

    runtime = SillyTavernRuntime("http://127.0.0.1:18109")
    good = b"known-source"
    bodies = iter((b"another-service", b"wrong-runtime", good))
    monkeypatch.setattr(module, "PROMPT_MANAGER_HASH", hashlib.sha256(good).hexdigest())
    client = httpx.AsyncClient
    transport = httpx.MockTransport(lambda request: httpx.Response(200, content=next(bodies)))
    monkeypatch.setattr(
        module.httpx, "AsyncClient", lambda **args: client(transport=transport, **args)
    )

    await runtime.probe()
    assert runtime.status()["usable"] and runtime.status()["probe_failures"] == 1
    runtime.last_probe -= 10
    await runtime.probe()
    assert runtime.status()["state"] == "unreachable" and not runtime.status()["usable"]
    runtime.last_probe -= 10
    await runtime.probe()
    assert runtime.status()["state"] == "ready" and runtime.status()["usable"]
