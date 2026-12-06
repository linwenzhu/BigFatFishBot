import asyncio
import itertools
import json
from dataclasses import replace

import httpx
import pytest
from pydantic import ValidationError
from test_d12_taffy_skill import request_for
from test_d13_unified_fastapi import KEY, TOKENS, admin_do, admin_login, allow, client, setup_core
from test_durable_v2 import accept, claim, submit, until
from test_kimi_model import KEYS, response
from test_unified_core_v2 import BOT, FRIEND, actor, envelope, provision

from bigfatfish.budget import BudgetExceeded, ModelBudget
from bigfatfish.conversation import EngineManager, TurnLimits
from bigfatfish.files import atomic_write, private_dir
from bigfatfish.model import (
    Completion,
    EmptyCompletion,
    ModelCapabilityError,
    ModelRateLimited,
    ModelRates,
    ModelTimeout,
    ModelUnavailable,
)
from bigfatfish.model_provider import build_model, default_registry
from bigfatfish.providers.config import Capabilities, CatalogEntry, Connection
from bigfatfish.providers.deepseek import native_search_model
from bigfatfish.settings import Settings
from bigfatfish.sillytavern import SillyTavernEngine
from bigfatfish.store import Store
from bigfatfish.unified.api import create_app
from bigfatfish.unified.model_control import ModelControl

SMALL = "mistral-small-2603"
LARGE = "mistral-large-4-0"
HIDDEN = "合成推理不能写入聊天、日志或记忆"
SAMPLE = [
    {"role": "user", "content": "今天带了蓝色台本。"},
    {"role": "assistant", "content": "我记得。"},
    {"role": "user", "content": "我带的是什么颜色？"},
]


def configuration(tmp_path):
    directory = private_dir(tmp_path / "private")
    secret = directory / "synthetic-key"
    atomic_write(secret, "synthetic-only-key")
    path = directory / "profiles.json"
    providers = {
        name: dict(
            adapter_type=adapter, display_name=title, base_url=base, api_key_file=str(secret)
        )
        for name, adapter, title, base in (
            ("mistral-cloud", "mistral", "Mistral", "https://api.mistral.ai/v1"),
            ("service-east", "openai-compatible", "East", "https://east.example/v1"),
            ("service-west", "openai-compatible", "West", "https://west.example/v1"),
        )
    }
    profiles = {
        "mistral-large": dict(provider_id="mistral-cloud", model_id=LARGE, reasoning_effort="low"),
        "mistral-small": dict(provider_id="mistral-cloud", model_id=SMALL),
        **{
            f"{region}-chat": dict(
                provider_id=f"service-{region}",
                model_id="shared-model",
                rates=dict(input=1_000_000, output=2_000_000, cached=500_000, write=0),
                capabilities=dict(
                    json_mode=region == "east",
                    json_schema=region == "east",
                    function_calling=region == "east",
                    reasoning=region == "east",
                    model_catalog=True,
                    context_window=8192,
                    max_output_tokens=256,
                ),
                **(
                    dict(
                        token_field="max_completion_tokens",
                        reasoning_effort="high",
                        reasoning_reserve=24,
                    )
                    if region == "east"
                    else {}
                ),
            )
            for region in ("east", "west")
        },
    }
    return path, {"providers": providers, "profiles": profiles}


def settings_for(tmp_path, path, **options):
    return Settings(
        _env_file=None,
        **(
            KEYS
            | dict(
                model_profiles_file=path,
                global_daily_cost_micros=200_000,
                input_price_micros_per_million=300_000,
                output_price_micros_per_million=1_200_000,
            )
            | options
        ),
    )


async def test_registry_loads_multi_instances_models_and_old_selection(tmp_path):
    path, config = configuration(tmp_path)
    atomic_write(path, json.dumps(config))
    selection = path.with_name("selected.json")
    settings = settings_for(tmp_path, path, model_selection_file=selection)
    async with httpx.AsyncClient(
        transport=httpx.MockTransport(lambda _: pytest.fail("network"))
    ) as http:
        control = ModelControl(settings, http)
        assert control.active == "deepseek"
        assert control.profiles["mistral-large"].identity.provider_id == "mistral-cloud"
        assert (
            control.profiles["mistral-small"].consent_scope
            == control.profiles["mistral-large"].consent_scope
        )
        east, west = control.profiles["east-chat"], control.profiles["west-chat"]
        assert east.name == west.name and east.consent_scope != west.consent_scope
        atomic_write(selection, '{"provider":"kimi"}')
        assert ModelControl(settings, http).active == "kimi"
        atomic_write(selection, '{"provider":"other"}')
        with pytest.raises(ValueError, match="选择文件"):
            ModelControl(settings, http)


@pytest.mark.parametrize(
    "fault", ["adapter", "duplicate", "unknown", "missing_key", "prices", "rights"]
)
async def test_invalid_provider_configuration_fails_closed(tmp_path, fault):
    path, config = configuration(tmp_path)
    config["active_profile"] = "east-chat"
    if fault == "adapter":
        config["providers"]["service-east"]["adapter_type"] = "unknown-type"
    elif fault == "unknown":
        config["active_profile"] = "unknown-profile"
    elif fault == "missing_key":
        config["providers"]["service-east"]["api_key_file"] = str(path.with_name("absent"))
    elif fault == "prices":
        del config["profiles"]["east-chat"]["rates"]
    atomic_write(
        path,
        json.dumps(config)
        if fault != "duplicate"
        else '{"providers":{},"providers":{},"profiles":{}}',
    )
    if fault == "rights":
        path.chmod(0o644)
    async with httpx.AsyncClient(
        transport=httpx.MockTransport(lambda _: pytest.fail("network"))
    ) as http:
        with pytest.raises(ValueError):
            ModelControl(settings_for(tmp_path, path), http)


async def test_compatible_explicit_options_usage_and_errors(tmp_path):
    path, config = configuration(tmp_path)
    atomic_write(path, json.dumps(config))
    inbox = []
    result_model, finish, text = "shared-model", "stop", '{"reply":"蓝色。"}'

    def wire(request):
        payload = json.loads(request.content)
        inbox.append((request.url.host, payload))
        return response(payload, model=result_model, content=text, finish=finish)

    async with (
        httpx.AsyncClient(transport=httpx.MockTransport(wire)) as http,
        Store.open(":memory:") as store,
    ):
        settings = settings_for(tmp_path, path)
        east = build_model(settings, http, "east-chat")
        west = build_model(settings, http, "west-chat")
        for options in (
            {"json_mode": True},
            {"json_schema": {}},
            {"tools": [{"type": "function"}]},
        ):
            with pytest.raises(ModelCapabilityError):
                await west.complete(SAMPLE, max_tokens=32, **options)
        with pytest.raises(ModelCapabilityError, match="output_limit"):
            await east.complete(SAMPLE, max_tokens=256)
        assert not inbox
        schema = {"name": "reply", "schema": {"type": "object"}}
        budget = ModelBudget(store, east, settings)
        result = await budget.complete(
            "synthetic", SAMPLE, max_tokens=32, json_schema=schema, temperature=0.7, top_p=0.5
        )
        assert result.text.endswith('。"}') and result.reasoning_tokens == 17
        assert inbox[-1] == (
            "east.example",
            dict(
                model="shared-model",
                messages=SAMPLE,
                max_completion_tokens=56,
                reasoning_effort="high",
                response_format={"type": "json_schema", "json_schema": schema},
            ),
        )
        assert result.estimated_micros == 120
        assert await store._rows("SELECT cached,cache_write,reasoning FROM d15_model_usage") == [
            (20, 30, 17)
        ]
        with pytest.raises(ModelCapabilityError, match="context_limit"):
            await budget.complete("synthetic", SAMPLE, max_tokens=32, input_reserve=8192)
        result_model = "unverified"
        with pytest.raises(ModelUnavailable, match="unexpected_model_identity"):
            await budget.complete("synthetic", SAMPLE, max_tokens=32)
        assert (
            await store._rows("SELECT count(*) FROM d13_model_meter WHERE estimated IS NULL")
        ) == [(1,)]
        result_model, finish = "shared-model", "length"
        with pytest.raises(EmptyCompletion, match="truncated") as failure:
            await budget.complete("synthetic", SAMPLE, max_tokens=32)
        assert failure.value.estimated_micros == 120
        finish, text = "stop", ""
        with pytest.raises(EmptyCompletion, match="empty"):
            await budget.complete("synthetic", SAMPLE, max_tokens=32)
        budget.settings = settings.model_copy(update={"global_daily_cost_micros": 1})
        with pytest.raises(BudgetExceeded):
            await budget.complete("synthetic", SAMPLE, max_tokens=32)


def mistral_catalog():
    return {
        "data": [
            dict(
                id=LARGE,
                aliases=["mistral-large-4"],
                capabilities={"completion_chat": True, "function_calling": True},
            ),
            dict(
                id="mistral-small-4-0-26-03",
                aliases=[SMALL],
                capabilities={"completion_chat": True, "function_calling": True},
            ),
        ]
    }


async def test_mistral_direct_chat_catalog_tools_and_errors(tmp_path):
    path, config = configuration(tmp_path)
    atomic_write(path, json.dumps(config))
    requests = []
    failure = None
    tool = {
        "type": "function",
        "function": {"name": "calculator", "parameters": {"type": "object"}},
    }

    async def wire(req):
        assert req.url.host == "api.mistral.ai"
        assert req.headers["Authorization"] == "Bearer synthetic-only-key"
        if req.method == "GET":
            assert req.url.path == "/v1/models"
            return httpx.Response(200, json=mistral_catalog())
        assert req.url.path == "/v1/chat/completions"
        if failure == "rate":
            return httpx.Response(429, json={"message": HIDDEN})
        if failure == "timeout":
            await asyncio.sleep(1)
        payload = json.loads(req.content)
        requests.append(payload)
        if "tools" in payload:
            return response(payload, model=SMALL, content=None, tool=True, finish="tool_calls")
        if payload["model"] == SMALL:
            return response(payload, model="mistral-small-4-0-26-03", content="蓝色。")
        return response(
            payload,
            model="mistral-large-4" if failure != "id" else "mistral-small-latest",
            content=[
                {"type": "thinking", "thinking": [{"type": "text", "text": HIDDEN}]},
                {"type": "text", "text": '{"reply":'},
                {"type": "text", "text": '"蓝色。"}'},
            ],
        )

    async with (
        httpx.AsyncClient(transport=httpx.MockTransport(wire)) as http,
        Store.open(":memory:") as store,
    ):
        settings = settings_for(tmp_path, path)
        large = build_model(settings, http, "mistral-large")
        small = build_model(settings, http, "mistral-small")
        assert (await large.catalog())[0] == CatalogEntry(
            LARGE, ("mistral-large-4",), ("completion_chat", "function_calling"), accepts_chat=True
        )
        assert SMALL in await small.models()
        result = await ModelBudget(store, large, settings).complete(
            "a", SAMPLE, max_tokens=64, json_mode=True
        )
        assert result.text == '{"reply":"蓝色。"}' and result.tool_reasoning is None
        assert HIDDEN not in repr(result)
        assert requests[-1] == dict(
            model=LARGE,
            messages=SAMPLE,
            reasoning_effort="low",
            max_tokens=64,
            response_format={"type": "json_object"},
        )
        assert result.model_version == "mistral-large-4" and result.estimated_micros == 121
        call = (await small.complete(SAMPLE, max_tokens=64, tools=[tool])).tool_calls[0]
        assistant = {
            "role": "assistant",
            "content": None,
            "tool_calls": [
                {
                    "type": "function",
                    "id": call.id,
                    "function": dict(name=call.name, arguments=call.arguments),
                }
            ],
        }
        reply = await small.complete(
            SAMPLE + [assistant, {"role": "tool", "tool_call_id": call.id, "content": "5"}],
            max_tokens=64,
        )
        assert reply.text == "蓝色。"
        assert requests[-1]["messages"][-1]["tool_call_id"] == call.id
        assert requests[-1]["reasoning_effort"] == "none"
        assert HIDDEN not in json.dumps(requests, ensure_ascii=False)
        failure = "id"
        with pytest.raises(ModelUnavailable, match="unexpected_model_identity"):
            await large.complete(SAMPLE, max_tokens=64)
        failure = "rate"
        with pytest.raises(ModelRateLimited, match="rate_limited"):
            await large.complete(SAMPLE, max_tokens=64)
        failure = "timeout"
        large.timeout = 0.01
        with pytest.raises(ModelTimeout):
            await large.complete(SAMPLE, max_tokens=64)


class FakeProvider:
    def __init__(self, connection, profile, _http):
        self.name = profile.model_id
        self.timeout = connection.timeout
        self.capabilities = Capabilities(json_mode=True, model_catalog=True)
        self.rates = ModelRates(1_000_000, 2_000_000)
        self.last_model_id = None

    def output_bound(self, max_tokens):
        return max_tokens

    def quality_options(self, max_tokens, options):
        return options | {"max_tokens": max_tokens}

    async def catalog(self):
        return (CatalogEntry(self.name),)

    async def complete(self, messages, *, max_tokens, json_mode=False, **options):
        self.last_model_id = self.name
        text = '{"reply":"工具替身收到。"}' if json_mode else "工具替身收到。"
        return Completion(text, 100, 20, model_version=self.name)


async def test_registration_of_no_http_fake_and_rate_snapshot(tmp_path):
    path, config = configuration(tmp_path)
    config["providers"]["fake-service"] = config["providers"]["service-east"] | {
        "adapter_type": "fake-adapter",
        "display_name": "Fake fixture",
    }
    config["profiles"]["fake-chat"] = dict(provider_id="fake-service", model_id="fake-model")
    config["active_profile"] = "fake-chat"
    atomic_write(path, json.dumps(config))
    registry = default_registry()
    registry.register("fake-adapter", FakeProvider)
    settings = settings_for(tmp_path, path)
    async with (
        httpx.AsyncClient(transport=httpx.MockTransport(lambda _: pytest.fail("network"))) as http,
        Store.open(":memory:") as store,
    ):
        control = ModelControl(settings, http, registry=registry)
        model = control.model
        entered = asyncio.Event()
        complete = asyncio.Event()
        original = model.complete

        async def blocked(*args, **options):
            entered.set()
            await complete.wait()
            return await original(*args, **options)

        model.complete = blocked
        budget = ModelBudget(store, model, settings)
        pending = asyncio.create_task(budget.complete("fake-user", SAMPLE, max_tokens=32))
        await entered.wait()
        budget.model = control.profiles["mistral-large"]
        model.rates = ModelRates(40_000_000, 99_000_000)
        complete.set()
        result = await pending
        assert result.text == "工具替身收到。" and result.estimated_micros == 140
        assert await store._rows(
            "SELECT provider, model, profile_id, estimated FROM d14_model_labels "
            "JOIN d15_model_usage USING(id) JOIN d13_model_meter USING(id)"
        ) == [("fake-service", "fake-model", "fake-chat", 140)]


async def channel_message(http, text, nonce):
    task = await submit(http, envelope(text, key=f"d15-fixture-{next(nonce)}"))
    parts = []
    while True:
        current = await until(
            lambda: http.get(task),
            lambda result: result.json()["state"] != "pending" or result.json()["reply_ready"],
        )
        if current.json()["state"] != "pending":
            return "".join(parts)
        part = await claim(http, task)
        parts.append(part["text"])
        await accept(http, task, part)


async def test_mistral_two_lanes_three_personas_rollback_and_fake_extension(tmp_path):
    path, config = configuration(tmp_path)
    config["providers"]["fake-service"] = config["providers"]["service-east"] | {
        "adapter_type": "fake-adapter",
        "display_name": "Fake fixture",
    }
    config["profiles"]["fake-chat"] = dict(provider_id="fake-service", model_id="fake-model")
    atomic_write(path, json.dumps(config))
    registry = default_registry()
    registry.register("fake-adapter", FakeProvider)
    settings = Settings.model_validate(
        provision(tmp_path).model_dump()
        | KEYS
        | dict(
            model_profiles_file=path,
            model_selection_file=path.with_name("selected.json"),
            model_catalog_probe_enabled=True,
            model_web_switch_enabled=True,
            experimental_director=True,
            agent_web_enabled=True,
            global_daily_cost_micros=200_000,
            input_price_micros_per_million=300_000,
            output_price_micros_per_million=1_200_000,
        )
    )
    posted = []

    def wire(request):
        if request.url.path == "/v1/models":
            return httpx.Response(200, json=mistral_catalog())
        payload = json.loads(request.content)
        posted.append(payload)
        note = "我在，听见了。"
        body = (
            json.dumps({"reply": note}, ensure_ascii=False)
            if "response_format" in payload
            else note
        )
        if request.url.host == "api.mistral.ai":
            body = [
                {"type": "thinking", "thinking": [{"type": "text", "text": HIDDEN}]},
                {"type": "text", "text": body},
            ]
        return response(payload, model=payload["model"], content=body)

    async with (
        httpx.AsyncClient(transport=httpx.MockTransport(wire)) as http,
        Store.open(":memory:") as qq,
        Store.open(":memory:") as wx,
    ):
        control = ModelControl(settings, http, registry=registry)
        directory = await setup_core(settings, qq, wx, control.model, (16, 2_000_000, 250_000))
        directory.model_control = control
        native = native_search_model(settings, http)
        for unit in directory.services.values():
            unit.bot.model_services = control.services
            unit.bot.agent.native_model = native
        control.validate_active(directory)
        core = create_app(directory, TOKENS, admin_key=KEY)
        nonce = itertools.count(1)
        q_user, w_user = actor("qq", BOT, FRIEND), actor("ilink", BOT, FRIEND)
        for store, user in ((qq, q_user), (wx, w_user)):
            await allow(store, user)
            for persona in ("ace_taffy", "shen_jianwei"):
                await store.grant_persona(user, persona, True)
        await wx.select_persona(w_user, "shen_jianwei")
        try:
            async with client(core) as admin, client(core, "qq") as q, client(core, "ilink") as w:
                headers = await admin_login(admin)

                async def send(lane, content):
                    return await channel_message(lane, content, nonce)

                assert "听见" in await send(q, "合成：默认助手基线")
                before = (await qq._rows("SELECT requests FROM model_daily WHERE scope='global'"))[
                    0
                ][0]
                switch = {"action": "model_switch", "model_profile": "mistral-small"}
                assert (await admin_do(admin, headers, switch)).status_code == 409
                assert (
                    await admin_do(admin, headers, switch | {"action": "model_probe"})
                ).status_code == 200
                assert (await admin_do(admin, headers, switch)).status_code == 200
                assert ModelControl(settings, http, registry=registry).previous == "deepseek"
                assert all(
                    unit.bot.agent.native_model is native for unit in directory.services.values()
                )
                assert "同意此处理" in await send(q, "合成：未授权的历史")
                assert "同意此处理" in await send(w, "合成：未授权的私聊")
                assert len(posted) == 1
                assert "已同意" in await send(q, "/model consent mistral-cloud")
                assert "已同意" in await send(q, "/model status mistral-cloud")
                assert "已同意" in await send(w, "/model consent mistral-cloud")
                assert "听见" in await send(q, "合成：默认助手使用 Mistral")
                assert "听见" in await send(w, "合成：见微排练完一起回去？")
                await qq.select_persona(q_user, "ace_taffy")
                assert "听见" in await send(q, "合成：塔菲主播今天玩什么？")
                assert (await qq._rows("SELECT requests FROM model_daily WHERE scope='global'"))[0][
                    0
                ] == before + 2
                assert len(await wx._rows("SELECT id FROM turns")) == 1
                assert "已撤回" in await send(q, "/model withdraw mistral-cloud")
                scope = control.model.consent_scope
                assert not await qq.model_consent(q_user, scope)
                assert "尚未同意" in await send(q, "/model status mistral-cloud")
                assert await wx.model_consent(w_user, scope)
                assert "已删除" in await send(w, "/forget")
                assert not await wx.model_consent(w_user, scope)
                assert HIDDEN not in str(await qq._rows("SELECT answer FROM turns"))
                assert HIDDEN not in json.dumps(posted, ensure_ascii=False)
                assert any("response_format" in item and item["model"] == SMALL for item in posted)
                state = (await admin.get("/v2/admin/models")).json()
                row = next(row for row in state["profiles"] if row["profile_id"] == "mistral-small")
                assert row["actual_model"] == SMALL and row["today_usage"]["requests"] == 3
                assert "synthetic-only-key" not in json.dumps(state)
                assert (
                    await admin_do(
                        admin, headers, {"action": "model_rollback", "model_profile": "deepseek"}
                    )
                ).status_code == 200
                assert (await send(q, "合成：显式回退后继续")).strip()
                assert posted[-1]["model"] == "deepseek-flash"
                assert (
                    await admin_do(
                        admin, headers, {"action": "model_probe", "model_profile": "fake-chat"}
                    )
                ).status_code == 200
                assert (
                    await admin_do(
                        admin, headers, {"action": "model_switch", "model_profile": "fake-chat"}
                    )
                ).status_code == 200
                assert "已同意" in await send(q, "/model consent fake-service")
                count = len(posted)
                assert "工具替身" in await send(q, "测试纯本地 Provider")
                assert len(posted) == count
        finally:
            await directory.close()


@pytest.mark.parametrize("usable", [True, False])
async def test_mistral_sillytavern_composition_contract_and_legacy_fallback(tmp_path, usable):
    path, config = configuration(tmp_path)
    atomic_write(path, json.dumps(config))
    assembled = "合成 Native Prompt Manager 输出。"
    posted = []

    class NativePromptFixture:
        async def prepare(self, request, structured):
            assert request.persona == "ace_taffy" and not structured
            return [{"role": "user", "content": assembled}], None

    def upstream(req):
        payload = json.loads(req.content)
        posted.append(payload)
        return response(payload, model=SMALL, content="一起找存档。")

    request = replace(request_for(), limits=TurnLimits(2, 80_000, 50_000))
    engines = EngineManager(
        {request.persona: "sillytavern"},
        factories={"sillytavern": lambda *_: SillyTavernEngine(NativePromptFixture())},
        native_status=lambda: {"usable": usable},
    )
    settings = settings_for(tmp_path, path)
    async with (
        httpx.AsyncClient(transport=httpx.MockTransport(upstream)) as http,
        Store.open(":memory:") as store,
    ):
        model = build_model(settings, http, "mistral-small")
        result = await engines.generate(request, ModelBudget(store, model, settings))
        assert result.engine == ("sillytavern" if usable else "legacy")
        assert result.completion.text == "一起找存档。"
        assert result.completion.model_version == SMALL
        packet = json.dumps(posted, ensure_ascii=False)
        assert assembled in packet if usable else "主播与观众" in packet
    await engines.close()


def test_provider_proxy_is_restricted_to_loopback(tmp_path):
    key = tmp_path / "provider.key"
    key.write_text("test-key")
    key.chmod(0o600)
    base = {
        "adapter_type": "openai-compatible",
        "display_name": "AIHubMix",
        "base_url": "https://aihubmix.com/v1",
        "api_key_file": key,
    }
    connection = Connection(**base, proxy="http://127.0.0.1:7890")
    assert connection.proxy == "http://127.0.0.1:7890"
    for invalid in (
        "http://example.com:8080",
        "http://user:pass@127.0.0.1:7890",
        "http://127.0.0.1:7890/path",
        "socks5://127.0.0.1:7890",
    ):
        with pytest.raises(ValidationError):
            Connection(**base, proxy=invalid)


async def test_compatible_strips_message_names(tmp_path):
    path, config = configuration(tmp_path)
    atomic_write(path, json.dumps(config))
    inbox = []

    def wire(request):
        payload = json.loads(request.content)
        inbox.append(payload)
        return response(payload, model="shared-model", content="ok")

    messages = [
        {"role": "system", "name": "example_user", "content": "示例"},
        {"role": "user", "content": "你好"},
    ]
    async with httpx.AsyncClient(transport=httpx.MockTransport(wire)) as http:
        model = build_model(settings_for(tmp_path, path), http, "east-chat")
        await model.complete(messages, max_tokens=32)
    assert inbox[-1]["messages"] == [
        {"role": "system", "content": "示例"},
        {"role": "user", "content": "你好"},
    ]
