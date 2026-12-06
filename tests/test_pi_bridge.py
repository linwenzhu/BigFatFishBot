"""Tests for the bidirectional Pi JSON-RPC bridge using a fake Python worker."""

from __future__ import annotations

import asyncio
import sys
from collections.abc import Callable
from pathlib import Path

import pytest

from bigfatfish.agent.bridge import (
    BridgeError,
    BridgeProtocolError,
    BridgeTimeout,
    PiBridge,
    WorkerExited,
)

WORKER = Path(__file__).with_name("pi_worker_fixture.py")
ALLOWED_ENV = {"PATH", "HOME", "LANG", "TMPDIR"}
# CPython and macOS may add locale variables while starting the interpreter;
# they are not secrets and cannot be suppressed from the parent environment.
PLATFORM_LOCALE_ENV = {"LC_CTYPE", "__CF_USER_TEXT_ENCODING"}


def make_bridge(**kwargs: object) -> PiBridge:
    return PiBridge(WORKER, command=[sys.executable, "-u"], **kwargs)


async def wait_until(predicate: Callable[[], bool], timeout: float = 3.0) -> None:
    loop = asyncio.get_running_loop()
    deadline = loop.time() + timeout
    while loop.time() < deadline:
        if predicate():
            return
        await asyncio.sleep(0.01)
    raise AssertionError("condition was not met before timeout")


@pytest.fixture
async def bridge():
    instance = make_bridge()
    await instance.start()
    yield instance
    await instance.close()


async def test_start_initialize_health_and_one_process(bridge: PiBridge):
    status = bridge.status()
    assert status.running is True
    assert status.pid is not None
    assert status.pending == 0
    assert status.restarts == 0

    initialized = await bridge.initialize()
    assert initialized["ok"] is True
    assert initialized["protocol"] == 1
    assert initialized["pid"] == status.pid

    first = await bridge.health()
    second = await bridge.request("echo", {"value": "same-process"})
    assert first["pid"] == status.pid
    assert second["pid"] == status.pid
    assert second["value"] == "same-process"
    assert bridge.status().pid == status.pid


async def test_worker_environment_excludes_secrets(monkeypatch: pytest.MonkeyPatch):
    monkeypatch.setenv("OPENAI_API_KEY", "sk-must-not-leak")
    monkeypatch.setenv("DEEPSEEK_API_KEY", "dk-must-not-leak")
    monkeypatch.setenv("SECRET_TOKEN", "must-not-leak")
    instance = make_bridge()
    await instance.start()
    try:
        initialized = await instance.initialize()
    finally:
        await instance.close()
    keys = set(initialized["env_keys"])
    assert "OPENAI_API_KEY" not in keys
    assert "DEEPSEEK_API_KEY" not in keys
    assert "SECRET_TOKEN" not in keys
    assert keys <= ALLOWED_ENV | PLATFORM_LOCALE_ENV


async def test_request_error_response(bridge: PiBridge):
    with pytest.raises(BridgeError) as caught:
        await bridge.request("worker.error")
    assert caught.value.code == -32042
    assert "synthetic worker failure" in str(caught.value)
    assert caught.value.method == "worker.error"
    assert bridge.running is True


async def test_model_and_tool_requests_run_concurrently(bridge: PiBridge):
    order: list[tuple[str, str]] = []
    events: list[dict[str, object]] = []

    async def model(params):
        order.append(("model", "start"))
        assert params["run_id"] == "run-concurrent"
        await asyncio.sleep(0.15)
        order.append(("model", "end"))
        return {"text": "synthetic completion"}

    async def tool(params):
        assert params["run_id"] == "run-concurrent"
        order.append(("tool", "executed"))
        return {"ok": True}

    result = await bridge.run_agent(
        {"run_id": "run-concurrent", "mode": "model_tool"},
        {"model.complete": model, "tool.execute": tool},
        timeout=3,
        on_event=events.append,
    )

    assert [step for step, _ in order] == ["model", "tool", "model"]
    assert order[0] == ("model", "start")
    assert order[2] == ("model", "end")
    assert result["run_id"] == "run-concurrent"
    assert result["text"] == "done"
    outputs = [item["result"] for item in result["results"]]
    assert {"text": "synthetic completion"} in outputs
    assert {"ok": True} in outputs
    await wait_until(lambda: any(event.get("event") == "started" for event in events))
    assert bridge.status().pending == 0


async def test_agent_event_notifications(bridge: PiBridge):
    notifications: list[tuple[str, object]] = []
    events: list[dict[str, object]] = []
    bridge.set_notification_handler(lambda method, params: notifications.append((method, params)))

    result = await bridge.run_agent(
        {"run_id": "run-events", "mode": "event"},
        {},
        timeout=3,
        on_event=events.append,
    )

    assert result["text"] == "evented"
    await wait_until(
        lambda: (
            len(events) >= 2
            and sum(1 for method, _ in notifications if method == "agent.event") >= 2
        )
    )
    assert [event["n"] for event in events if "n" in event] == [1, 2]
    assert all(method == "agent.event" for method, _ in notifications)


async def test_timeout_fails_pending_but_worker_survives(bridge: PiBridge):
    with pytest.raises(BridgeTimeout) as caught:
        await bridge.request("agent.run", {"mode": "hang"}, timeout=0.1)
    assert "timed out" in str(caught.value)
    assert bridge.status().pending == 0
    assert bridge.running is True

    echoed = await bridge.request("echo", {"value": "after-timeout"})
    assert echoed["value"] == "after-timeout"


async def test_late_response_after_timeout_is_ignored(bridge: PiBridge):
    with pytest.raises(BridgeTimeout):
        await bridge.request("echo", {"value": "late", "delay": 0.2}, timeout=0.05)

    # The late response has an id that is no longer pending; it must not
    # fail or desynchronise the next request.
    echoed = await bridge.request("echo", {"value": "after-late"}, timeout=3)
    assert echoed["value"] == "after-late"
    assert bridge.status().pending == 0
    assert bridge.running is True


async def test_worker_crash_fails_pending_and_lazy_restarts():
    instance = make_bridge()
    await instance.start()
    try:
        pid = instance.status().pid
        with pytest.raises(BridgeError):
            await instance.request("worker.crash", timeout=3)
        await wait_until(lambda: not instance.status().running)
        status = instance.status()
        assert status.pid is None
        assert status.last_error is not None
        assert "exited" in status.last_error
        assert status.restarts == 0

        recovered = await instance.request("echo", {"value": "lazy"})
        assert recovered["value"] == "lazy"
        assert instance.status().running is True
        assert instance.status().pid != pid
        assert instance.status().restarts == 1
    finally:
        await instance.close()


async def test_explicit_restart_replaces_worker(bridge: PiBridge):
    first = await bridge.health()
    await bridge.restart()
    second = await bridge.health()
    assert first["pid"] != second["pid"]
    assert bridge.status().restarts == 1
    assert bridge.status().running is True
    assert bridge.status().last_error is None


async def test_cancellation_sends_agent_cancel(bridge: PiBridge, tmp_path: Path):
    marker = tmp_path / "cancelled.marker"
    started = asyncio.Event()

    def on_event(event):
        if event.get("event") == "started":
            started.set()

    task = asyncio.create_task(
        bridge.run_agent(
            {"mode": "wait_cancel", "marker": str(marker)},
            {},
            timeout=5,
            on_event=on_event,
        )
    )
    await asyncio.wait_for(started.wait(), 3)
    task.cancel()
    with pytest.raises(asyncio.CancelledError):
        await task

    await wait_until(marker.exists)
    assert marker.read_text(encoding="utf-8") == "cancelled\n"
    await wait_until(lambda: bridge.status().pending == 0)
    assert bridge.running is True
    assert (await bridge.request("echo", {"value": "still-alive"}))["value"] == "still-alive"


@pytest.mark.parametrize(
    ("mode", "needle"),
    [
        ("malformed", "malformed JSON"),
        ("non_object", "not a JSON object"),
        ("oversized", "exceeds"),
        ("bad_response", "exactly one of result/error"),
        ("invalid_method", "invalid JSON-RPC method"),
    ],
)
async def test_bad_worker_stream_rejects_and_stops_worker(mode: str, needle: str):
    instance = make_bridge()
    await instance.start()
    try:
        with pytest.raises(BridgeProtocolError) as caught:
            await instance.request("agent.run", {"mode": mode}, timeout=5)
        assert needle in str(caught.value)
        await wait_until(lambda: not instance.status().running)
        assert instance.status().last_error is not None
        assert needle in instance.status().last_error
        assert instance.status().pending == 0
    finally:
        await instance.close()


async def test_unknown_worker_request_is_rejected_without_execution(
    bridge: PiBridge, tmp_path: Path
):
    marker = tmp_path / "should-not-exist"
    result = await bridge.run_agent(
        {"mode": "unknown_request", "marker": str(marker)},
        {},
        timeout=3,
    )
    error = result["results"][0]["error"]
    assert error["code"] == -32601
    assert "method not found" in error["message"]
    assert not marker.exists()


async def test_concurrent_requests_are_isolated_by_id(bridge: PiBridge):
    first = asyncio.create_task(bridge.request("echo", {"value": "first", "hold": True}))
    second = asyncio.create_task(bridge.request("echo", {"value": "second", "hold": True}))
    await asyncio.sleep(0.2)

    released = await bridge.request("release", timeout=3)
    assert released["released"] == ["second", "first"]
    assert (await first)["value"] == "first"
    assert (await second)["value"] == "second"
    assert bridge.status().pending == 0


async def test_invalid_outgoing_payloads_are_rejected(bridge: PiBridge):
    with pytest.raises(BridgeError):
        await bridge.request("bad method")
    with pytest.raises(BridgeError):
        await bridge.request("echo", ["not", "an", "object"])  # type: ignore[arg-type]
    with pytest.raises(BridgeError):
        await bridge.request("echo", {}, timeout=0)


async def test_close_fails_pending_requests_and_blocks_further_use():
    instance = make_bridge()
    await instance.start()
    task = asyncio.create_task(instance.request("agent.run", {"mode": "hang"}, timeout=5))
    await wait_until(lambda: instance.status().pending == 1)

    await instance.close()
    with pytest.raises(BridgeError):
        await task
    assert instance.running is False
    assert instance.status().closed is True
    with pytest.raises(BridgeError):
        await instance.request("echo", {"value": "closed"})
    await instance.close()  # idempotent


async def test_stderr_capture():
    instance = make_bridge(stderr="capture")
    await instance.start()
    try:
        await instance.request("worker.log")
        await wait_until(lambda: "worker log line" in instance.last_stderr)
        assert "worker log line" in instance.status().stderr_tail
    finally:
        await instance.close()


async def test_start_failure_sets_last_error():
    instance = PiBridge(WORKER, command=[str(WORKER) + "-missing"])
    with pytest.raises(BridgeError):
        await instance.start()
    status = instance.status()
    assert status.running is False
    assert status.pid is None
    assert status.last_error is not None
    assert "failed to start worker" in status.last_error
    await instance.close()


async def test_worker_exit_before_response_is_clear():
    instance = make_bridge()
    await instance.start()
    try:
        with pytest.raises(WorkerExited):
            await instance.request("worker.crash", timeout=3)
    finally:
        await instance.close()
