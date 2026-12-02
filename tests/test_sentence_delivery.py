import asyncio
import json
import logging

import httpx
import pytest
from test_d12_taffy_skill import V2
from test_unified_core_v2 import QQ, client

import bigfatfish.bot as bot_module
from bigfatfish.bot import Bot
from bigfatfish.cli import JSONLog
from bigfatfish.dispatcher import Dispatcher
from bigfatfish.messages import Message, sentence_chunks
from bigfatfish.model import Completion
from bigfatfish.persona.config import DeliveryStyle, Persona
from bigfatfish.persona.style import (
    chat_length_instruction,
    effective_style,
    save_delivery_override,
)
from bigfatfish.settings import Settings
from bigfatfish.store import Store
from bigfatfish.unified.api import create_app
from bigfatfish.unified.channel import RemoteChannel
from bigfatfish.unified.service import CoreService


@pytest.mark.parametrize(
    ("value", "expected"),
    [
        ("第一句。第二句。第三句。", ["第一句", "第二句", "第三句"]),
        ("真有意思？！你来吗？我等你！", ["真有意思？！", "你来吗？", "我等你！"]),
        ("好耶!!!😺是这样。", ["好耶!!!😺", "是这样"]),
        ("游戏开始。喵！👩🏽‍💻塔菲在呢喵～", ["游戏开始。喵！👩🏽‍💻", "塔菲在呢喵～"]),
        ("第一句。\n👍🏽\n第二句！", ["第一句。\n👍🏽", "第二句！"]),
        ("等等……真的？后来呢？", ["等等……真的？", "后来呢？"]),
        ("Hold on... Really?! I see.", ["Hold on...", "Really?!", "I see."]),
        (
            "Ask Dr. Chen about v2.1 at 3.14. This works!",
            ["Ask Dr. Chen about v2.1 at 3.14.", "This works!"],
        ),
        ("Lua e.g. tables and arrays. Easy!", ["Lua e.g. tables and arrays.", "Easy!"]),
        (
            "看 https://example.org/v2.1?q=yes&x=3.14。再说",
            ["看 https://example.org/v2.1?q=yes&x=3.14", "再说"],
        ),
        ("用 `fn(3.14, 'a!')` 就行。再试", ["用 `fn(3.14, 'a!')` 就行", "再试"]),
        (
            "她说：“别走。听我说！”我就留下。后来呢？",
            ["她说：“别走。听我说！”我就留下", "后来呢？"],
        ),
        ("这句有逗号、顿号，都保留。", ["这句有逗号、顿号，都保留"]),
        ("第一行\n第二行", ["第一行", "第二行"]),
        ("```js\nf(1.2);\nf('x?');\n```\n解释。", ["```js\nf(1.2);\nf('x?');\n```\n解释。"]),
        ('{\n "message": "你好。再见！"\n}', ['{\n "message": "你好。再见！"\n}']),
        ("> For example.\n> Keep this!\n写完了。", ["> For example.\n> Keep this!\n写完了。"]),
    ],
)
def test_sentence_boundaries(value, expected):
    assert sentence_chunks(value, 1800, 5) == expected


def test_part_cap_balances_sentences_and_uses_available_channel_bytes():
    assert sentence_chunks("一。二。三。四。五。六。七。", 1800, 5) == [
        "一。二",
        "三。四",
        "五",
        "六",
        "七",
    ]
    assert sentence_chunks("ABCDEFGH XYZabcdefghijklmno", 16, 2) == [
        "ABCDEFGH XYZabcd",
        "efghijklmno",
    ]
    assert sentence_chunks("只回复这一句。", 1800, 5) == ["只回复这一句"]


def test_published_vera_delivery_preset_preserves_the_role_card(tmp_path):
    source = V2.parents[2] / "reply-delivery.json"
    preferences = tmp_path / "reply-delivery.json"
    preferences.write_bytes(source.read_bytes())
    preferences.chmod(0o600)
    persona = Persona(id="shen_jianwei", name="角色", version=6, core="示例")
    style = effective_style(persona, preferences)
    assert style.layout == "sentence" and style.max_bubbles == 5
    assert (style.delay_min, style.delay_max) == (0.4, 1.2)
    assert "一到三个自然短句" in chat_length_instruction(style, "今天过得怎么样")
    assert not chat_length_instruction(style, "详细解释原理和代码")
    assert persona.reply_style.layout == "single" and persona.core == "示例"


def test_startup_layout_is_visible_in_the_production_formatter(caplog):
    logging.getLogger("release").warning(
        "conversation_engine_configured",
        extra={"reply_layout": "sentence", "unapproved_payload": "private"},
    )
    info = json.loads(JSONLog().format(caplog.records[0]))
    assert info["reply_layout"] == "sentence"
    assert "unapproved_payload" not in info


class ScriptedModel:
    name = "local-stub"

    def __init__(self):
        self.calls = []

    async def complete(self, messages, **options):
        self.calls.append(messages)
        text = "收到喵！😸这条很好玩。下回再来？"
        return Completion(json.dumps({"reply": text}) if options.get("json_mode") else text, 10, 5)


@pytest.fixture
def config(tmp_path):
    roles = tmp_path / "personas"
    roles.mkdir()
    (roles / V2.name).write_bytes(V2.read_bytes())
    path = tmp_path / "shared" / "delivery.json"
    save_delivery_override(
        path,
        "ace_taffy",
        DeliveryStyle(
            layout="sentence",
            max_bubbles=5,
            delay_min=0,
            delay_max=0,
            length="brief",
        ),
    )
    return Settings(
        _env_file=None,
        data_dir=tmp_path,
        persona_dir=roles,
        reply_delivery_file=path,
        merge_seconds=0,
        user_per_minute=60,
        agent_tools_enabled=False,
    )


async def authorize(store, user):
    await store.register(user)
    await store.set_state(user, "allowed")
    await store.consent(user)
    await store.grant_persona(user, "ace_taffy", True)
    await store.select_persona(user, "ace_taffy")


def message(channel, message_id, send, sender="owner"):
    return Message(
        channel=channel,
        account="local",
        sender=sender,
        message_id=message_id,
        text="合成话题",
        reply=send,
    )


@pytest.mark.parametrize("change", ["switch", "withdraw", "reject"])
async def test_wechat_stops_after_confirmed_prefix(config, monkeypatch, change):
    async with Store.open(":memory:") as store:
        model = ScriptedModel()
        app = Bot(config, store, model)
        accepted = []
        attempts = []

        async def send(text, index):
            attempts.append(index)
            if index and change == "reject":
                raise OSError
            accepted.append(text)

        event = message("ilink", "one", send)
        await authorize(store, event.user)

        async def wait(_):
            if change == "switch":
                await store.select_persona(event.user, "default")
            elif change == "withdraw":
                await store.reset(event.user, forget=True)

        monkeypatch.setattr(bot_module, "wait_for_bubble", wait)
        await app.handle([event])
        assert len(model.calls) == 1 and accepted == ["收到喵！😸"]
        assert attempts == ([0, 1] if change == "reject" else [0])
        rows = await store.history(event.user, 3, persona_id="ace_taffy")
        assert [row[2] for row in rows] == ([] if change == "withdraw" else accepted)


async def test_first_bubble_immediate_and_a_wait_does_not_hold_other_users(config, monkeypatch):
    async with Store.open(":memory:") as store:
        model = ScriptedModel()
        app = Bot(config, store, model)
        lane = Dispatcher(app.handle, 8, 0)
        waiting, release = asyncio.Event(), asyncio.Event()
        order = []

        async def pace(_):
            if not waiting.is_set():
                waiting.set()
                await release.wait()

        def sender(label):
            async def send(text, index):
                order.append((label, index, text))

            return send

        first = message("ilink", "first", sender("first"))
        next_turn = message("ilink", "next", sender("next"))
        peer = message("ilink", "peer", sender("peer"), sender="friend")
        await authorize(store, first.user)
        await authorize(store, peer.user)
        monkeypatch.setattr(bot_module, "wait_for_bubble", pace)
        pending = await lane.submit(first)
        await asyncio.wait_for(waiting.wait(), 2)
        assert order == [("first", 0, "收到喵！😸")]
        following = await lane.submit(next_turn)
        assert await asyncio.wait_for(await lane.submit(peer), 2)
        assert [group for group, _, _ in order] == ["first", "peer", "peer", "peer"]
        release.set()
        assert await asyncio.wait_for(pending, 2)
        assert await asyncio.wait_for(following, 2)
        assert [group for group, _, _ in order] == [
            "first",
            "peer",
            "peer",
            "peer",
            "first",
            "first",
            "next",
            "next",
            "next",
        ]
        assert len(model.calls) == 3
        await lane.close(2)


@pytest.mark.parametrize("failure", [False, True])
async def test_qq_numbered_receipts_and_wechat_have_identical_sent_text(config, failure):
    async with Store.open(":memory:") as store:
        model = ScriptedModel()
        core = CoreService(config, store, model, receipt_seconds=2)
        qq, wechat = [], []

        async def wx_send(text, index):
            wechat.append((index, text))

        async def qq_send(text, index):
            qq.append((index, text))
            if failure and index == 1:
                raise OSError

        left, right = message("ilink", "wx", wx_send), message("qq", "qq", qq_send)
        await authorize(store, left.user)
        await authorize(store, right.user)
        await core.bot.handle([left])
        async with client(core, QQ) as http:
            bridge = RemoteChannel(http, "qq", poll_seconds=0.005)
            await asyncio.wait_for(await bridge.submit(right), 3)
            await bridge.close()
        assert qq == (wechat[:2] if failure else wechat)
        assert len(model.calls) == 2
        assert all(
            "一到三个自然短句" in str(request) and "自称输出协议" in str(request)
            for request in model.calls
        )
        assert await store._rows(
            "SELECT position,outcome FROM outbound_parts ORDER BY position"
        ) == (
            [(0, "accepted"), (1, "unknown"), (2, "cancelled")]
            if failure
            else [(0, "accepted"), (1, "accepted"), (2, "accepted")]
        )
        old_reply = (await store.history(right.user, 1, persona_id="ace_taffy"))[0][2]
        assert old_reply == ("收到喵！😸" if failure else "\n".join(text for _, text in wechat))
        await core.close()


async def test_admin_shared_preferences_are_validated_audited_and_seen_by_both_services(config):
    secret = "admin" * 13
    base = "http://127.0.0.1:8810"
    async with Store.open(":memory:") as store, Store.open(":memory:") as wx_db:
        core = CoreService(config, store, ScriptedModel())
        wx = Bot(config, wx_db, ScriptedModel())
        app = create_app(core, {"qq": QQ}, admin_key=secret)
        async with httpx.AsyncClient(transport=httpx.ASGITransport(app=app), base_url=base) as http:
            login = await http.post(
                "/v2/admin/login", json={"credential": secret}, headers={"Origin": base}
            )
            headers = {"Origin": base, "X-CSRF-Token": login.json()["csrf"]}
            body = {
                "action": "reply_delivery",
                "persona": "ace_taffy",
                "reply_delivery": {
                    "layout": "natural",
                    "max_bubbles": 4,
                    "delay_min": 0.5,
                    "delay_max": 1,
                    "length": "detailed",
                },
            }
            invalid = body | {"reply_delivery": body["reply_delivery"] | {"delay_max": 0.3}}
            assert (
                await http.post("/v2/admin/confirmation", json=invalid, headers=headers)
            ).status_code == 422
            token = await http.post("/v2/admin/confirmation", json=body, headers=headers)
            op = body | token.json()
            assert (
                await http.post("/v2/admin/operations", json=op, headers=headers)
            ).status_code == 200
            assert (
                await http.post("/v2/admin/operations", json=op, headers=headers)
            ).status_code == 409
            roles = (await http.get("/v2/admin/personas")).json()
            assert (
                next(row for row in roles if row["id"] == "ace_taffy")["reply_delivery"]
                == body["reply_delivery"]
            )
            assert (await http.get("/v2/admin/events")).json()[0]["action"] == "reply_delivery"
            role = wx.personas.registry.get("ace_taffy")
            assert effective_style(role, wx.delivery_file).layout == "natural"
            assert (
                effective_style(wx.personas.registry.get("default"), wx.delivery_file).layout
                == "single"
            )
        await core.close()
