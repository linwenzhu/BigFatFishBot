import asyncio
import json

import httpx
import pytest
from test_d13_unified_fastapi import setup_core
from test_d15_provider_architecture import configuration, settings_for
from test_unified_core_v2 import SyntheticModel, provision

from bigfatfish.files import atomic_write
from bigfatfish.model_provider import build_model
from bigfatfish.providers.transport import ProviderHTTP
from bigfatfish.store import Store
from bigfatfish.unified.model_control import ModelControl


async def test_model_probes_keep_one_proxy_pool_until_requests_drain(tmp_path, monkeypatch):
    path, config = configuration(tmp_path)
    config["providers"]["service-east"]["proxy"] = "http://127.0.0.1:7777"
    atomic_write(path, json.dumps(config))
    settings = settings_for(tmp_path, path, model_catalog_probe_enabled=True)
    clients = []
    closed = []
    project_http = ProviderHTTP(transport=httpx.MockTransport(lambda _: pytest.fail("wrong route")))
    started, finish = asyncio.Event(), asyncio.Event()
    mode = "ok"

    async def upstream(_request):
        if mode == "fail":
            return httpx.Response(503)
        if mode == "hold":
            started.set()
            await finish.wait()
        return httpx.Response(200, json={"data": [{"id": "shared-model"}]})

    class TrackedClient(httpx.AsyncClient):
        def __init__(self, **options):
            assert options["proxy"] == "http://127.0.0.1:7777"
            clients.append(self)
            super().__init__(transport=httpx.MockTransport(upstream), trust_env=False)

        async def aclose(self):
            closed.append(self)
            await super().aclose()

    monkeypatch.setattr("bigfatfish.providers.transport._proxy_client", TrackedClient)
    async with project_http as http:
        control = ModelControl(settings, http)
        old = control.profiles["east-chat"]
        assert old.http is build_model(settings, http, "east-chat").http
        assert await asyncio.gather(control.probe("east-chat"), control.probe("east-chat")) == [
            True,
            True,
        ]
        mode = "fail"
        assert not await control.probe("east-chat")
        mode = "hold"
        request = asyncio.create_task(control.probe("east-chat"))
        await started.wait()
        request.cancel()
        with pytest.raises(asyncio.CancelledError):
            await request
        mode = "ok"
        assert await control.probe("east-chat")
        assert len(clients) == 1 and not closed
    await project_http.aclose()
    assert closed == clients and project_http.is_closed and clients[0].is_closed


async def test_standard_chat_metrics_do_not_count_a_ready_pi_worker(tmp_path):
    settings = provision(tmp_path)
    async with Store.open(tmp_path / "qq.sqlite3") as qq, Store.open(tmp_path / "wx.sqlite3") as wx:
        directory = await setup_core(settings, qq, wx, SyntheticModel())
        bot = directory.primary.bot
        user = "fixture"
        await qq.register(user)
        await qq.set_state(user, "allowed")
        await qq.consent(user)
        bot.agent.runtime_mode = "pi"
        await bot.chat(user, "你好，今天想聊聊天。")
        observations = bot.runtime_metrics.describe()
        assert observations["paths"] == {"direct": 1}
        assert observations["sample_count"] == 1
        assert observations["pi_attempts"] == observations["pi_runs"] == 0
        assert observations["http_posts_per_turn"] == {0: 1}
        assert observations["response_ms"]["p95"] >= 0
        assert observations["outcomes"] == {"completed": 1}
