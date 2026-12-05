import asyncio
import itertools
import json
import os
from dataclasses import replace
from pathlib import Path

import httpx
import pytest
from test_d12_taffy_skill import request_for
from test_d13_unified_fastapi import KEY, TOKENS, admin_do, admin_login, allow, client, setup_core
from test_durable_v2 import accept, claim, submit, until
from test_unified_core_v2 import BOT, FRIEND, actor, envelope, provision

from bigfatfish.agent.runtime import EvidenceContext, Route
from bigfatfish.agent.tools import CalcArgs, Context, Registry, Result, Tool, calculate
from bigfatfish.budget import BudgetExceeded, ModelBudget
from bigfatfish.conversation import EngineManager, TurnLimits
from bigfatfish.conversation_context import snapshot
from bigfatfish.kimi import STANDARD_RATES, Kimi
from bigfatfish.model import EmptyCompletion, ModelRates, ModelUnavailable
from bigfatfish.persona.config import Persona
from bigfatfish.persona.dialogue import generate
from bigfatfish.settings import Settings
from bigfatfish.sillytavern import SillyTavernEngine, SillyTavernRuntime
from bigfatfish.store import Store
from bigfatfish.unified.api import create_app
from bigfatfish.unified.model_control import ModelControl

ROOT = Path(__file__).resolve().parents[1]
MODEL = "kimi-k3.1-pro"
SECRET_REASONING = "synthetic reasoning must never persist"
KEYS = {"kimi_api_key": "local-kimi-fixture", "deepseek_api_key": "local-deepseek-fixture"}
SAMPLE = [{"role": "user", "content": "仅作本地测试"}]


def response(
    body, *, model=MODEL, content="这下有节目了喵！先看看存档。", finish="stop", tool=False
):
    message = {"role": "assistant", "content": content, "reasoning_content": SECRET_REASONING}
    if tool:
        message["tool_calls"] = [
            {
                "id": "step_1",
                "type": "function",
                "function": {"name": "calculator", "arguments": '{"expression":"2+3"}'},
            }
        ]
    return httpx.Response(
        200,
        json={
            "id": "local-id",
            "object": "chat.completion",
            "created": 1,
            "model": model,
            "choices": [{"index": 0, "message": message, "finish_reason": finish}],
            "usage": {
                "prompt_tokens": 100,
                "completion_tokens": 30,
                "total_tokens": 130,
                "prompt_tokens_details": {"cached_tokens": 20, "cache_write_tokens": 30},
                "completion_tokens_details": {"reasoning_tokens": 17},
            },
        },
    )


async def test_moonshot_wire_parameters_and_billing():
    def wire(request):
        assert request.url == "https://api.moonshot.ai/v1/chat/completions"
        assert request.headers["Authorization"] == "Bearer local-kimi-fixture"
        payload = json.loads(request.content)
        assert payload == {
            "model": MODEL,
            "messages": SAMPLE,
            "max_completion_tokens": 800,
            "reasoning_effort": "low",
            "response_format": {"type": "json_object"},
        }
        return response(payload, content='{"reply":"模拟"}')

    settings = Settings(_env_file=None, **KEYS)
    async with (
        httpx.AsyncClient(transport=httpx.MockTransport(wire)) as http,
        Store.open(":memory:") as db,
    ):
        model = Kimi(settings, http=http)
        budget = ModelBudget(db, model, settings)
        result = await budget.complete(
            "quota", SAMPLE, max_tokens=32, json_mode=True, temperature=0.48, top_p=0.9
        )
        assert result.text == '{"reply":"模拟"}' and SECRET_REASONING not in repr(result)
        assert (result.model_version, result.finish_reason) == (MODEL, "stop")
        assert (result.reasoning_tokens, result.cached_input_tokens, result.cache_write_tokens) == (
            17,
            20,
            30,
        )
        assert result.estimated_micros == 464 and await db.model_cost_today() == 464
        budget.settings = settings.model_copy(update={"global_daily_cost_micros": 1000})
        with pytest.raises(BudgetExceeded):
            await budget.complete("quota", SAMPLE, max_tokens=32)
    assert STANDARD_RATES.cost(100, 30) == 500
    assert ModelRates(2_000_000, 10_000_000, 200_000, 4_000_000).cost(100, 30) == 700


async def test_compatible_endpoint_explicit_capabilities_and_model_identity():
    settings = Settings(
        _env_file=None,
        **KEYS,
        kimi_api_flavor="compatible",
        kimi_base_url="https://provider.example/v1",
        kimi_model="provider/kimi-k3.1-pro",
        kimi_response_model_ids={"kimi-k3.1-pro-20261023"},
        kimi_input_price_micros_per_million=2_000_000,
        kimi_output_price_micros_per_million=10_000_000,
        kimi_cached_input_price_micros_per_million=400_000,
        kimi_cache_write_price_micros_per_million=3_000_000,
    )
    actual = "kimi-k3.1-pro-20261023"

    def wire(req):
        assert req.url.host == "provider.example"
        assert json.loads(req.content) == {
            "messages": SAMPLE,
            "model": settings.kimi_model,
            "max_tokens": 800,
        }
        return response(None, model=actual)

    async with httpx.AsyncClient(transport=httpx.MockTransport(wire)) as http:
        model = Kimi(settings, http=http)
        assert (await model.complete(SAMPLE, max_tokens=32, json_mode=True)).model_version == actual
        with pytest.raises(ModelUnavailable, match="tools_not_supported"):
            await model.complete(SAMPLE, max_tokens=32, tools=[{"type": "function"}])
        actual = "deepseek-flash"
        with pytest.raises(ModelUnavailable, match="unexpected_model_identity"):
            await model.complete(SAMPLE, max_tokens=32, json_mode=True)
        with pytest.raises(ValueError, match="费率"):
            Kimi(
                settings.model_copy(update={"kimi_output_price_micros_per_million": None}),
                http=http,
            )
        with pytest.raises(ValueError, match="DeepSeek API"):
            Kimi(
                settings.model_copy(
                    update={"kimi_base_url": httpx.URL("https://api.deepseek.com/v1")}
                ),
                http=http,
            )


async def test_reasoning_only_truncation_and_request_timeout_are_bounded():
    transport = httpx.MockTransport(lambda req: response(None, content=None, finish="length"))
    async with httpx.AsyncClient(transport=transport) as http:
        with pytest.raises(EmptyCompletion, match="length") as error:
            await Kimi(Settings(_env_file=None, **KEYS), http=http).complete(SAMPLE, max_tokens=32)
        assert error.value.completion_tokens == 30 and SECRET_REASONING not in str(error.value)

    async def deadline(req):
        await asyncio.sleep(1)
        raise AssertionError("request should already be cancelled")

    async with httpx.AsyncClient(transport=httpx.MockTransport(deadline)) as http:
        with pytest.raises(ModelUnavailable, match="TimeoutError"):
            await Kimi(Settings(_env_file=None, **KEYS, kimi_timeout=0.01), http=http).complete(
                SAMPLE, max_tokens=32
            )


async def test_function_tool_reasoning_is_replayed_only_in_the_live_loop(tmp_path):
    requests = []

    def wire(req):
        payload = json.loads(req.content)
        requests.append(payload)
        if len(requests) == 1:
            return response(payload, tool=True, content=None, finish="tool_calls")
        assistant, tool = payload["messages"][-2:]
        assert assistant["reasoning_content"] == SECRET_REASONING
        assert tool["tool_call_id"] == assistant["tool_calls"][0]["id"]
        return response(payload, content="完成")

    settings = Settings.model_validate(
        provision(tmp_path).model_dump()
        | KEYS
        | {"agent_tools_enabled": True, "agent_web_enabled": True}
    )
    async with (
        httpx.AsyncClient(transport=httpx.MockTransport(wire)) as http,
        Store.open(":memory:") as qq,
        Store.open(":memory:") as wx,
    ):
        model = Kimi(settings, http=http)
        directory = await setup_core(settings, qq, wx, model)
        bot = directory.primary.bot
        await allow(qq, "tool-user")
        await qq.grant_model_consent("tool-user", model.consent_scope)
        assert "web_search" not in bot.agent.availability(bot.personas.registry.get("default"))
        calc = Tool("calculator", "Calculate", CalcArgs, calculate, "numeric")
        ctx = Context("tool-user", "default", "turn", frozenset({"calculator"}), "Asia/Shanghai", 2)

        async def invoke(*_args):
            return Result("5")

        async def authorized():
            return True

        await bot.agent.plan(
            "tool-user",
            Route("calculation_plan", "2+3", plan=True),
            ctx,
            Registry(calc),
            EvidenceContext(),
            invoke,
            authorized,
            "",
        )
        assert len(requests) == 2
        assert await qq._rows("SELECT count(*) FROM turns") == [(0,)]
        assert await qq._rows("SELECT count(*) FROM quality_turns") == [(0,)]
        await directory.close()


async def test_both_channels_switch_with_consents_quality_and_rollback(tmp_path):
    sent = []
    key_values = itertools.count(1)

    def wire(req):
        if req.url.path == "/v1/models":
            return httpx.Response(
                200, json={"object": "list", "data": [{"id": MODEL, "object": "model"}]}
            )
        payload = json.loads(req.content)
        sent.append(payload)
        text = "这下有节目了喵！\n先看看存档。"
        if "response_format" in payload:
            text = json.dumps({"reply": text}, ensure_ascii=False)
        return response(payload, model=payload["model"], content=text)

    (tmp_path / "selection").mkdir(mode=0o700)
    settings = Settings.model_validate(
        provision(tmp_path).model_dump()
        | KEYS
        | {
            "model_web_switch_enabled": True,
            "model_catalog_probe_enabled": True,
            "model_selection_file": tmp_path / "selection" / "active.json",
            "experimental_director": True,
            "global_daily_cost_micros": 150_000,
            "input_price_micros_per_million": 300_000,
            "output_price_micros_per_million": 1_200_000,
        }
    )
    (settings.persona_dir / "ace_taffy.json").write_bytes(
        (ROOT / "characters/taffy/v2/ace_taffy.json").read_bytes()
    )
    async with (
        httpx.AsyncClient(transport=httpx.MockTransport(wire)) as upstream,
        Store.open(":memory:") as qq,
        Store.open(":memory:") as wx,
    ):
        control = ModelControl(settings, upstream)
        directory = await setup_core(settings, qq, wx, control.model, (100, 1_000_000, 300_000))
        directory.model_control = control
        app = create_app(directory, TOKENS, admin_key=KEY)

        async def message(http, text):
            url = await submit(http, envelope(text, key=f"sample-{next(key_values)}"))
            parts = []
            while True:
                x = await until(
                    lambda: http.get(url),
                    lambda r: r.json()["state"] != "pending" or r.json()["reply_ready"],
                )
                if x.json()["state"] != "pending":
                    break
                part = await claim(http, url)
                parts.append(part["text"])
                await accept(http, url, part)
            return "\n".join(parts)

        async with client(app) as admin, client(app, "qq") as q, client(app, "ilink") as w:
            assert (await admin.get("/v2/admin/models")).status_code == 401
            headers = await admin_login(admin)
            test = {"action": "model_probe", "model_provider": "kimi"}
            switch = {"action": "model_switch", "model_provider": "kimi"}
            assert (await admin.post("/v2/admin/confirmation", json=test)).status_code == 403
            assert (await admin_do(admin, headers, switch)).status_code == 409
            assert (await admin_do(admin, headers, test)).status_code == 200
            assert (await admin_do(admin, headers, switch)).status_code == 200
            assert (
                directory.route("qq").bot.model
                is directory.route("ilink").bot.model
                is control.model
            )
            assert ModelControl(settings, upstream).active == "kimi"
            qu, wu = actor("qq", BOT, FRIEND), actor("ilink", BOT, FRIEND)
            for db, user, persona in ((qq, qu, "ace_taffy"), (wx, wu, "shen_jianwei")):
                await allow(db, user)
                await db.grant_persona(user, persona, True)
                await db.select_persona(user, persona)
            assert "同意此处理" in await message(q, "未授权时先别发给供应商")
            assert not sent
            for lane in (q, w):
                assert "已同意" in await message(lane, "/model consent kimi")
                await message(lane, "/quality consent")
            await asyncio.gather(message(q, "SC：塔菲看看存档"), message(w, "今天要忙到几点？"))
            assert len(sent) == 2
            assert any("主播与观众" in json.dumps(p["messages"], ensure_ascii=False) for p in sent)
            assert any(p.get("response_format") == {"type": "json_object"} for p in sent)
            assert all(
                "山岭折纸秘密" not in json.dumps(p["messages"], ensure_ascii=False) for p in sent
            )
            for db in (qq, wx):
                [(metadata,)] = await db._rows("SELECT metadata FROM quality_capture")
                assert (
                    json.loads(metadata)["actual_model"] == MODEL
                    and SECRET_REASONING not in metadata
                )
                assert all(
                    SECRET_REASONING not in answer
                    for (answer,) in await db._rows("SELECT answer FROM turns")
                )
            await message(q, "接着聊刚才的游戏")
            history = json.dumps(sent[-1]["messages"], ensure_ascii=False)
            assert "塔菲看看存档" in history and "今天要忙到几点" not in history
            assert SECRET_REASONING not in history
            assert len(await qq._rows("SELECT id FROM turns")) == 2
            assert "已撤回" in await message(q, "/model withdraw kimi")
            assert not await qq.model_consent(qu, control.model.consent_scope)
            assert await wx.model_consent(wu, control.model.consent_scope)
            assert (
                await admin_do(
                    admin, headers, {"action": "model_switch", "model_provider": "deepseek"}
                )
            ).status_code == 200
            assert (
                control.active == "deepseek"
                and ModelControl(settings, upstream).active == "deepseek"
            )
            info = await admin.get("/v2/admin/models")
            assert "local-kimi-fixture" not in info.text
            kimi = next(p for p in info.json()["profiles"] if p["provider"] == "kimi")
            assert kimi["actual_model"] == MODEL and kimi["today_usage"]["requests"] == 3
            assert kimi["today_usage"]["estimated_micros"] == 1392
            await message(q, "回退后恢复既有同意下的聊天")
            assert sent[-1]["model"] == "deepseek-flash" and sent[-1]["thinking"] == {
                "type": "disabled"
            }
            await wx._write("UPDATE users SET consent=0 WHERE id=?", (wu,))
            assert not await wx.model_consent(wu, control.profiles["kimi"].consent_scope)
        await directory.close()


async def test_json_retry_keeps_both_costs_and_only_final_text():
    seen = []

    def wire(req):
        payload = json.loads(req.content)
        seen.append(payload)
        return response(
            payload, content='{"reply":null}' if "response_format" in payload else "只发送这段"
        )

    settings = Settings(_env_file=None, **KEYS)
    async with (
        httpx.AsyncClient(transport=httpx.MockTransport(wire)) as http,
        Store.open(":memory:") as db,
    ):
        budget = ModelBudget(db, Kimi(settings, http=http), settings)
        result, state, belief, intent, story = await generate(
            budget, "user", "问题", {"conflict"}, lambda _: SAMPLE, max_tokens=128, model_options={}
        )
        assert (state, belief, intent, story) == (None, None, None, None)
        assert result.text == "只发送这段" and result.estimated_micros == 928
        assert len(seen) == 2 and "response_format" not in seen[1]


@pytest.mark.skipif(
    not os.getenv("BFF_D14_NATIVE_URL"), reason="requires isolated pinned SillyTavern"
)
@pytest.mark.parametrize("persona_id", ["ace_taffy", "shen_jianwei"])
async def test_pinned_native_prompt_reaches_kimi_with_local_transport(persona_id):
    runtime = SillyTavernRuntime(
        os.environ["BFF_D14_NATIVE_URL"], Path(os.environ["BFF_TEST_CHROMIUM"]), 1
    )
    engine = EngineManager(
        {persona_id: "sillytavern"},
        factories={"sillytavern": lambda *_: SillyTavernEngine(runtime)},
        shutdown=runtime.close,
    )

    def wire(req):
        body = json.loads(req.content)
        packed = json.dumps(body["messages"], ensure_ascii=False)
        assert body["model"] == MODEL and body["reasoning_effort"] == "low"
        assert "工具证据：42" in packed and SECRET_REASONING not in packed
        if persona_id == "ace_taffy":
            assert "主播与观众" in packed and "上一条弹幕" in packed and "小游戏" in packed
            assert "自称" in packed and "SC：游戏存档坏了" in packed
            return response(body)
        assert "沈见微" in packed and "一起改错拍" in packed and "蓝色台本" in packed
        assert body["response_format"] == {"type": "json_object"}
        return response(body, content='{"reply":"行，我陪你从头听一遍。"}')

    request = replace(request_for(), limits=TurnLimits(2, 40_000, 150_000))
    if persona_id == "shen_jianwei":
        role = Persona.model_validate_json(
            (ROOT / "characters/vera/shen_jianwei.json").read_bytes()
        )
        question = "要不要一起改错拍？"
        request = replace(
            request,
            persona=persona_id,
            version=role.version,
            text=question,
            director=True,
            context=replace(
                request.context,
                persona=snapshot(role, question, [], lambda _: False),
                history=((142, "我拿的是蓝色台本。", "知道了。"),),
                state_instructions="请以 JSON 对象回复，reply 为可见文字。",
            ),
        )
    settings = Settings(_env_file=None, **KEYS)
    try:
        async with (
            httpx.AsyncClient(transport=httpx.MockTransport(wire)) as http,
            Store.open(":memory:") as db,
        ):
            result = await engine.generate(
                request, ModelBudget(db, Kimi(settings, http=http), settings)
            )
            expected = "存档。" if persona_id == "ace_taffy" else "听一遍。"
            assert result.engine == "sillytavern" and result.completion.text.endswith(expected)
    finally:
        await engine.close()
