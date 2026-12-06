import asyncio
import shutil
from pathlib import Path

import pytest

from bigfatfish.agent.pi_runtime import PiRuntime, completion_payload, pi_messages_to_chat
from bigfatfish.model import Completion, ToolCall
from bigfatfish.settings import Settings

SCRIPT = Path(__file__).resolve().parents[1] / "runtimes/pi/src/main.ts"
pytestmark = pytest.mark.skipif(
    not SCRIPT.is_file() or not shutil.which("node"), reason="Pi worker/Node not installed"
)


def settings() -> Settings:
    return Settings(
        _env_file=None,
        pi_runtime_enabled=True,
        pi_worker_script=SCRIPT,
        agent_timeout=15,
        agent_model_loops=3,
        agent_tool_calls=3,
    )


def test_pi_messages_drop_thinking_and_convert_tools():
    messages = [
        {"role": "system", "content": "system"},
        {"role": "user", "content": "question"},
        {
            "role": "assistant",
            "content": [
                {"type": "thinking", "thinking": "never persist this"},
                {"type": "text", "text": "checking"},
                {
                    "type": "toolCall",
                    "id": "call-1",
                    "name": "calculator",
                    "arguments": {"expression": "2+2"},
                },
            ],
        },
        {
            "role": "toolResult",
            "toolCallId": "call-1",
            "content": [{"type": "text", "text": "4"}],
        },
    ]
    chat = pi_messages_to_chat(messages)
    assert chat[2]["role"] == "assistant"
    assert chat[2]["content"] == "checking"
    assert chat[2]["tool_calls"][0]["id"] == "call-1"
    assert chat[3] == {"role": "tool", "tool_call_id": "call-1", "content": "4"}
    assert "never persist this" not in str(chat)


def test_completion_payload_maps_usage_and_tools():
    completion = Completion(
        "",
        21,
        4,
        (ToolCall("call-1", "calculator", '{"expression":"2+2"}'),),
        model_version="actual-model",
        finish_reason="tool_calls",
    )
    payload = completion_payload(completion, "configured-model")
    assert payload["model"] == "actual-model"
    assert payload["finish_reason"] == "tool_calls"
    assert payload["tool_calls"] == [
        {"id": "call-1", "name": "calculator", "arguments": '{"expression":"2+2"}'}
    ]
    assert payload["usage"] == {"input": 21, "output": 4}


async def test_pi_runtime_executes_real_pi_loop_with_fake_model_and_tool():
    runtime = PiRuntime(settings())
    calls = []

    async def model(messages, tools, max_tokens):
        calls.append("model")
        if len(calls) == 1:
            return {
                "text": "",
                "tool_calls": [
                    {"id": "call-1", "name": "calculator", "arguments": '{"expression":"2+2"}'}
                ],
                "usage": {"input": 20, "output": 5},
                "model": "fake-model",
                "finish_reason": "tool_calls",
            }
        return {
            "text": "4",
            "tool_calls": [],
            "usage": {"input": 30, "output": 2},
            "model": "fake-model",
            "finish_reason": "stop",
        }

    async def tool(name, arguments):
        calls.append("tool")
        assert name == "calculator" and arguments == {"expression": "2+2"}
        return {"content": "4", "details": {"value": 4}, "is_error": False}

    try:
        result = await runtime.plan(
            run_id="test-run",
            messages=[
                {"role": "system", "content": "You are a test agent."},
                {"role": "user", "content": "2+2"},
            ],
            tools=[
                {
                    "name": "calculator",
                    "label": "Calculator",
                    "description": "math",
                    "parameters": {
                        "type": "object",
                        "properties": {"expression": {"type": "string"}},
                        "required": ["expression"],
                    },
                }
            ],
            model_complete=model,
            tool_execute=tool,
            max_model_calls=3,
            max_tool_calls=3,
            max_tokens=32,
        )
    finally:
        await runtime.close()

    assert result.status == "completed"
    assert result.model_calls == 2
    assert result.tool_calls == 1
    assert calls == ["model", "tool", "model"]
    assert runtime.last_runs[-1].status == "completed"


async def test_agent_runtime_pi_plan_routes_model_and_tools(monkeypatch):
    from types import SimpleNamespace

    from bigfatfish.agent.pi_runtime import PiRunResult
    from bigfatfish.agent.runtime import AgentRuntime, EvidenceContext
    from bigfatfish.agent.tools import CalcArgs, Context, Registry, Result, Tool, calculate
    from bigfatfish.budget import ModelSnapshot
    from bigfatfish.model import Completion, ModelRates, ToolCall
    from bigfatfish.settings import Settings

    agent = object.__new__(AgentRuntime)
    agent.settings = Settings(
        _env_file=None,
        agent_model_loops=2,
        agent_tool_calls=2,
        agent_timeout=10,
    )
    provider_model = SimpleNamespace(
        name="test-model", capabilities=SimpleNamespace(function_calling=True)
    )
    agent.budget = SimpleNamespace(
        model=provider_model,
        snapshot=lambda: ModelSnapshot(provider_model, ModelRates(1, 1)),
    )

    async def fake_model(user, messages, authorized, revision, **options):
        assert messages[-1]["role"] == "user"
        assert options["tools"][0]["function"]["name"] == "calculator"
        return Completion(
            "",
            10,
            2,
            (ToolCall("call-1", "calculator", '{"expression":"2+2"}'),),
            model_version="test-model",
            finish_reason="tool_calls",
        )

    agent.model_request = fake_model
    calls = []

    class FakePi:
        available = True

        async def plan(self, **kwargs):
            calls.append("model")
            await kwargs["model_complete"](
                [{"role": "system", "content": "planner"}, {"role": "user", "content": "2+2"}],
                kwargs["tools"],
                32,
            )
            calls.append("tool")
            result = await kwargs["tool_execute"]("calculator", {"expression": "2+2"})
            assert result["is_error"] is False
            return PiRunResult(status="completed", stop_reason="stop", model_calls=1, tool_calls=1)

    agent.pi_runtime = FakePi()
    registry = Registry(
        Tool(
            "calculator",
            "math",
            CalcArgs,
            lambda args: __import__("asyncio").sleep(0, Result(str(calculate(args)))),
            "numeric",
        )
    )
    evidence = EvidenceContext()
    ctx = Context("user", "persona", "request", frozenset({"calculator"}), "Asia/Shanghai", 2)

    async def invoke(name, raw):
        seen = Result("4", structure={"value": 4})
        evidence.results.append((name, seen))
        return seen

    async def authorized():
        return True

    target = SimpleNamespace(kind="calculation_plan", raw="2+2")
    outcome = await agent.pi_plan(
        "user", target, ctx, registry, evidence, invoke, authorized, 1, {"calculator"}
    )
    assert outcome.tool_calls == 1
    assert evidence.planned is True
    assert evidence.model_calls == 1
    assert evidence.results[0][0] == "calculator"
    assert calls == ["model", "tool"]


async def test_admin_can_switch_to_pi_and_back(tmp_path):
    from test_d13_unified_fastapi import KEY, TOKENS, client, setup_core
    from test_unified_core_v2 import SyntheticModel, provision

    from bigfatfish.store import Store
    from bigfatfish.unified.api import create_app

    base = provision(tmp_path)
    settings = base.model_copy(
        update={
            "pi_runtime_enabled": True,
            "pi_worker_script": SCRIPT,
            "agent_timeout": 10,
        }
    )
    async with Store.open(tmp_path / "qq.sqlite3") as qq, Store.open(tmp_path / "wx.sqlite3") as wx:
        directory = await setup_core(settings, qq, wx, SyntheticModel())
        app = create_app(directory, TOKENS, admin_key=KEY)
        async with client(app) as http:
            login = await http.post(
                "/v2/admin/login",
                headers={"Origin": "http://127.0.0.1:8810"},
                json={"credential": KEY},
            )
            assert login.status_code == 200
            csrf = login.json()["csrf"]
            headers = {"Origin": "http://127.0.0.1:8810", "X-CSRF-Token": csrf}
            assert (await http.get("/v2/admin/runtime")).json()["active"] == "legacy"
            for target in ("pi", "legacy"):
                body = {"action": "runtime_switch", "runtime": target}
                nonce = await http.post("/v2/admin/confirmation", headers=headers, json=body)
                assert nonce.status_code == 200
                response = await http.post(
                    "/v2/admin/operations", headers=headers, json=body | nonce.json()
                )
                assert response.status_code == 200
                assert response.json()["active"] == target


async def test_legacy_and_pi_plan_same_fake_task(tmp_path):
    from types import SimpleNamespace

    from bigfatfish.agent.runtime import AgentRuntime, EvidenceContext
    from bigfatfish.agent.tools import CalcArgs, Context, Registry, Result, Tool, calculate
    from bigfatfish.budget import ModelSnapshot
    from bigfatfish.model import Completion, ModelRates, ToolCall
    from bigfatfish.settings import Settings

    settings = Settings(
        _env_file=None,
        pi_runtime_enabled=True,
        pi_worker_script=SCRIPT,
        agent_model_loops=2,
        agent_tool_calls=2,
        agent_timeout=10,
    )
    agent = object.__new__(AgentRuntime)
    agent.settings = settings
    provider_model = SimpleNamespace(
        name="test-model",
        capabilities=SimpleNamespace(function_calling=True),
    )
    agent.budget = SimpleNamespace(
        model=provider_model,
        snapshot=lambda: ModelSnapshot(provider_model, ModelRates(1, 1)),
    )
    agent.pi_runtime = PiRuntime(settings)
    agent.runtime_mode = "legacy"
    counter = {"model": 0}

    async def fake_model(user, messages, authorized, revision, **options):
        counter["model"] += 1
        if counter["model"] % 2 == 1:
            return Completion(
                "",
                10,
                2,
                (ToolCall("call-1", "calculator", '{"expression":"2+2"}'),),
                model_version="test-model",
                finish_reason="tool_calls",
            )
        return Completion("done", 20, 3, model_version="test-model", finish_reason="stop")

    agent.model_request = fake_model
    registry = Registry(Tool("calculator", "math", CalcArgs, calculate, "numeric"))
    target = SimpleNamespace(kind="calculation_plan", raw="2+2")

    def context():
        return Context("user", "persona", "request", frozenset({"calculator"}), "Asia/Shanghai", 2)

    async def invoke_factory(evidence):
        async def invoke(name, raw):
            seen = Result("4", structure={"value": 4})
            evidence.results.append((name, seen))
            return seen

        return invoke

    async def authorized():
        return True

    legacy = EvidenceContext()
    await agent.plan(
        "user", target, context(), registry, legacy, await invoke_factory(legacy), authorized, 1
    )
    model_calls_legacy = counter["model"]
    legacy_results = len(legacy.results)

    counter["model"] = 0
    agent.runtime_mode = "pi"
    pi = EvidenceContext()
    outcome = await agent.pi_plan(
        "user",
        target,
        context(),
        registry,
        pi,
        await invoke_factory(pi),
        authorized,
        1,
        {"calculator"},
    )
    await agent.close()

    assert legacy_results == pi.results.__len__() == 1
    assert outcome.tool_calls == 1
    assert model_calls_legacy == counter["model"] == 2


async def test_failed_pi_after_model_attempt_does_not_fallback(tmp_path):
    from types import SimpleNamespace

    from bigfatfish.agent.pi_runtime import PiRunResult
    from bigfatfish.agent.runtime import AgentRuntime, EvidenceContext
    from bigfatfish.agent.tools import CalcArgs, Context, Registry, Result, Tool, calculate
    from bigfatfish.budget import ModelSnapshot
    from bigfatfish.model import Completion, ModelRates
    from bigfatfish.settings import Settings

    settings = Settings(_env_file=None, agent_model_loops=2, agent_tool_calls=2, agent_timeout=5)
    agent = object.__new__(AgentRuntime)
    agent.settings = settings
    provider = SimpleNamespace(name="m", capabilities=SimpleNamespace(function_calling=True))
    agent.budget = SimpleNamespace(
        model=provider, snapshot=lambda: ModelSnapshot(provider, ModelRates(1, 1))
    )
    calls = {"model": 0}

    async def fake_model(user, messages, authorized, revision, **options):
        calls["model"] += 1
        return Completion("", 10, 2, model_version="m", finish_reason="stop")

    class FakePi:
        available = True

        async def plan(self, **kwargs):
            await kwargs["model_complete"](
                [{"role": "system", "content": "plan"}, {"role": "user", "content": "2+2"}],
                kwargs["tools"],
                32,
            )
            return PiRunResult(status="failed", model_attempts=1, tool_attempts=0)

    agent.model_request = fake_model
    agent.pi_runtime = FakePi()
    agent.runtime_mode = "pi"
    evidence = EvidenceContext()
    registry = Registry(Tool("calculator", "math", CalcArgs, calculate, "numeric"))
    ctx = Context("u", "p", "r", frozenset({"calculator"}), "Asia/Shanghai", 2)
    target = SimpleNamespace(kind="calculation_plan", raw="2+2")

    async def invoke(name, raw):
        seen = Result("4")
        evidence.results.append((name, seen))
        return seen

    async def authorized():
        return True

    await agent.plan("u", target, ctx, registry, evidence, invoke, authorized, 1)
    assert calls["model"] == 1
    assert evidence.model_attempted is True
    assert evidence.fallback is False


async def test_pi_unavailable_before_attempt_falls_back(tmp_path):
    from types import SimpleNamespace

    from bigfatfish.agent.pi_runtime import PiUnavailable
    from bigfatfish.agent.runtime import AgentRuntime, EvidenceContext
    from bigfatfish.agent.tools import CalcArgs, Context, Registry, Result, Tool, calculate
    from bigfatfish.budget import ModelSnapshot
    from bigfatfish.model import Completion, ModelRates
    from bigfatfish.settings import Settings

    settings = Settings(_env_file=None, agent_model_loops=2, agent_tool_calls=2, agent_timeout=5)
    agent = object.__new__(AgentRuntime)
    agent.settings = settings
    provider = SimpleNamespace(name="m", capabilities=SimpleNamespace(function_calling=True))
    agent.budget = SimpleNamespace(
        model=provider, snapshot=lambda: ModelSnapshot(provider, ModelRates(1, 1))
    )
    calls = {"model": 0}

    async def fake_model(user, messages, authorized, revision, **options):
        calls["model"] += 1
        return Completion("done", 10, 2, model_version="m", finish_reason="stop")

    class FakePi:
        available = True

        async def plan(self, **kwargs):
            raise PiUnavailable("startup failed")

    agent.model_request = fake_model
    agent.pi_runtime = FakePi()
    agent.runtime_mode = "pi"
    evidence = EvidenceContext()
    registry = Registry(Tool("calculator", "math", CalcArgs, calculate, "numeric"))
    ctx = Context("u", "p", "r", frozenset({"calculator"}), "Asia/Shanghai", 2)
    target = SimpleNamespace(kind="calculation_plan", raw="2+2")

    async def invoke(name, raw):
        return Result("4")

    async def authorized():
        return True

    await agent.plan("u", target, ctx, registry, evidence, invoke, authorized, 1)
    assert calls["model"] == 1
    assert evidence.fallback is True
    assert evidence.model_attempted is True


async def test_pi_worker_health_and_cleanup():
    runtime = PiRuntime(settings())
    try:
        info = await runtime.validate()
        assert info["pi_agent_core_version"] == "1.8.0"
        status = runtime.status()
        assert status["initialized"] is True
        assert status["running"] is True
        assert status["pid"]
        assert status["sdk_version"] == "1.8.0"
        assert status["protocol_version"] == "1.0"
        assert status["health"] == "ready"
        assert status["health_state"] == "ready"
        assert status["active_runs"] == 0
        assert status["validated_at"]
        assert status["max_concurrent_runs"] == 2
    finally:
        await runtime.close()
    status = runtime.status()
    assert status["running"] is False
    assert status["pid"] is None
    assert status["health"] == "stopped"


async def test_worker_crash_forces_new_handshake_and_next_task_succeeds():
    import os
    import signal

    runtime = PiRuntime(settings())
    try:
        await runtime.validate()
        first = runtime.status()
        assert first["initialized_pid"]
        os.kill(first["initialized_pid"], signal.SIGKILL)
        await asyncio.sleep(0.3)
        await runtime.validate()
        second = runtime.status()
        assert second["initialized"] is True
        assert second["initialized_pid"] != first["initialized_pid"]
        assert second["worker_generation"] > first["worker_generation"]

        async def model(messages, tools, max_tokens):
            return {
                "text": "ok",
                "tool_calls": [],
                "usage": {"input": 1, "output": 1},
                "model": "fake",
                "finish_reason": "stop",
            }

        async def tool(name, arguments):
            return {"content": "unused", "is_error": False}

        result = await runtime.plan(
            run_id="after-crash",
            messages=[
                {"role": "system", "content": "test"},
                {"role": "user", "content": "hello"},
            ],
            tools=[],
            model_complete=model,
            tool_execute=tool,
            max_model_calls=1,
            max_tool_calls=1,
            max_tokens=16,
        )
        assert result.status == "completed"
    finally:
        await runtime.close()


@pytest.mark.parametrize(
    ("status", "stage", "should_fallback"),
    [
        ("failed", "startup", True),
        ("failed", "handshake", True),
        ("failed", "execution", False),
        ("cancelled", "execution", False),
        ("timeout", "execution", False),
    ],
)
async def test_pi_failure_stage_controls_legacy_fallback(status, stage, should_fallback):
    from types import SimpleNamespace

    from bigfatfish.agent.pi_runtime import PiRunResult
    from bigfatfish.agent.runtime import AgentRuntime, EvidenceContext
    from bigfatfish.agent.tools import CalcArgs, Context, Registry, Result, Tool, calculate
    from bigfatfish.budget import ModelSnapshot
    from bigfatfish.model import Completion, ModelRates
    from bigfatfish.settings import Settings

    settings = Settings(_env_file=None, agent_model_loops=2, agent_tool_calls=2, agent_timeout=5)
    agent = object.__new__(AgentRuntime)
    agent.settings = settings
    provider = SimpleNamespace(name="m", capabilities=SimpleNamespace(function_calling=True))
    agent.budget = SimpleNamespace(
        model=provider, snapshot=lambda: ModelSnapshot(provider, ModelRates(1, 1))
    )
    calls = {"model": 0}

    async def fake_model(user, messages, authorized, revision, **options):
        calls["model"] += 1
        return Completion("done", 10, 2, model_version="m", finish_reason="stop")

    class FakePi:
        available = True

        async def plan(self, **kwargs):
            return PiRunResult(status=status, failure_stage=stage)

    agent.model_request = fake_model
    agent.pi_runtime = FakePi()
    agent.runtime_mode = "pi"
    evidence = EvidenceContext()
    registry = Registry(Tool("calculator", "math", CalcArgs, calculate, "numeric"))
    ctx = Context("u", "p", "r", frozenset({"calculator"}), "Asia/Shanghai", 2)
    target = SimpleNamespace(kind="calculation_plan", raw="2+2")

    async def invoke(name, raw):
        return Result("4")

    async def authorized():
        return True

    await agent.plan("u", target, ctx, registry, evidence, invoke, authorized, 1)
    assert evidence.fallback is should_fallback
    assert calls["model"] == (1 if should_fallback else 0)
