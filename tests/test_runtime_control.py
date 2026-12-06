"""RuntimeControl tests use fake services; no Pi worker, node or network is touched."""

import asyncio
import json
import stat
from pathlib import Path

import pytest

from bigfatfish.files import atomic_write, private_dir
from bigfatfish.unified import runtime_control
from bigfatfish.unified.runtime_control import (
    RuntimeBusy,
    RuntimeConflict,
    RuntimeControl,
    RuntimeUnavailable,
    RuntimeWriteError,
)

VALID_HANDSHAKE = {
    "protocol_version": "1.0",
    "versions_match_pin": True,
    "capabilities": {
        "concurrent_runs": True,
        "cancel": True,
        "model_rpc": "model.complete",
        "tool_rpc": "tool.execute",
        "event_notifications": "agent.event",
    },
}


class RecordingGate:
    def __init__(self, name, order):
        self.name = name
        self.order = order
        self.lock = asyncio.Lock()

    async def __aenter__(self):
        await self.lock.acquire()
        self.order.append(self.name)
        return self

    async def __aexit__(self, *exc):
        self.lock.release()
        return False


class FakeSettings:
    def __init__(self, data_dir):
        self.data_dir = Path(data_dir)
        self.agent_runtime = "legacy"


class FakeAgent:
    def __init__(self, pi_runtime=None):
        self.runtime_mode = "legacy"
        self.pi_runtime = pi_runtime


class FakeBot:
    def __init__(self, data_dir, pi_runtime=None):
        self.settings = FakeSettings(data_dir)
        self.agent = FakeAgent(pi_runtime)


class FakeService:
    def __init__(self, name, data_dir, pi_runtime=None, order=None):
        self.name = name
        self.bot = FakeBot(data_dir, pi_runtime)
        self.accepting = True
        self.jobs = {}
        self.inflight = {}
        self.workers = set()
        self.gate = RecordingGate(name, order if order is not None else [])


class FakeDirectory:
    def __init__(self, services):
        self.services = services
        self.primary = next(iter(services.values()), None)


class FakePi:
    def __init__(self, *, available=True, result=True, error=None):
        self._available = available
        self._result = result
        self._error = error
        self.validate_calls = 0

    @property
    def available(self):
        return self._available

    def status(self):
        return {
            "available": self._available,
            "active": False,
            "running": False,
            "pid": None,
            "restarts": 0,
            "last_error": None,
            "recent": [],
        }

    async def validate(self, *, force=False):
        self.validate_calls += 1
        self.last_force = force
        if self._error is not None:
            raise self._error
        return self._result


class FakeBridge:
    def __init__(self, initialized, health):
        self.initialized = initialized
        self.health_result = health

    async def initialize(self):
        return self.initialized

    async def health(self):
        return self.health_result


class BridgePi:
    """PiRuntime-shaped fake without validate(), exercising the handshake path."""

    def __init__(self, initialized, health):
        self.bridge = FakeBridge(initialized, health)
        self.gate = None

    @property
    def available(self):
        return True

    def status(self):
        return {"available": True, "active": False, "running": False, "pid": None}


def make_directory(tmp_path, pi_runtimes=None, names=("qq", "ilink"), order=None):
    runtimes = pi_runtimes or {}
    services = {
        name: FakeService(name, tmp_path / name, runtimes.get(name), order) for name in names
    }
    return FakeDirectory(services)


def write_json(path, data):
    private_dir(path.parent)
    atomic_write(path, json.dumps(data))


async def test_switch_pi_persists_one_shared_selection_and_updates_both_channels(tmp_path):
    pi = {"qq": FakePi(), "ilink": FakePi()}
    control = RuntimeControl.load(
        make_directory(tmp_path, pi), tmp_path / "state/agent-runtime.json"
    )

    result = await control.switch("pi")

    assert result["configured_runtime"] == "pi"
    assert result["effective_runtime"] == "pi"
    assert result["previous_runtime"] == "legacy"
    assert result["services"]["qq"]["active"] == "pi"
    assert result["services"]["ilink"]["active"] == "pi"
    assert all(service.bot.agent.runtime_mode == "pi" for service in control.services.values())
    payload = json.loads((tmp_path / "state/agent-runtime.json").read_text())
    assert payload == {
        "active": "pi",
        "previous": "legacy",
        "configured": "pi",
        "effective": "pi",
    }
    assert stat.S_IMODE((tmp_path / "state/agent-runtime.json").stat().st_mode) == 0o600
    assert stat.S_IMODE((tmp_path / "state").stat().st_mode) == 0o700
    assert all(fake.validate_calls == 1 for fake in pi.values())


@pytest.mark.parametrize("reason", ["accepting", "jobs", "inflight", "workers"])
async def test_switch_refuses_busy_channel(tmp_path, reason):
    pi = {"qq": FakePi(), "ilink": FakePi()}
    directory = make_directory(tmp_path, pi)
    service = directory.services["ilink"]
    if reason == "accepting":
        service.accepting = False
    else:
        setattr(service, reason, {"task": "busy"} if reason != "workers" else {"task"})

    control = RuntimeControl.load(directory, tmp_path / "agent-runtime.json")
    with pytest.raises(RuntimeBusy):
        await control.switch("pi")

    assert all(service.bot.agent.runtime_mode == "legacy" for service in control.services.values())
    assert control.describe()["effective_runtime"] == "legacy"
    assert not (tmp_path / "agent-runtime.json").exists()


async def test_pi_unavailable_is_refused_and_legacy_stays_usable(tmp_path):
    directory = make_directory(
        tmp_path,
        {"qq": FakePi(), "ilink": FakePi(available=False)},
    )
    control = RuntimeControl.load(directory, tmp_path / "agent-runtime.json")

    with pytest.raises(RuntimeUnavailable, match="ilink"):
        await control.switch("pi")
    assert control.describe()["effective_runtime"] == "legacy"
    assert not (tmp_path / "agent-runtime.json").exists()

    result = await control.switch("legacy")
    assert result["effective_runtime"] == "legacy"
    assert (tmp_path / "agent-runtime.json").is_file()


async def test_pi_validation_and_protocol_failures_are_refused(tmp_path):
    bad_validate = FakePi(error=RuntimeError("synthetic validator failure"))
    control = RuntimeControl.load(
        make_directory(tmp_path, {"qq": FakePi(), "ilink": bad_validate}),
        tmp_path / "agent-runtime.json",
    )
    with pytest.raises(RuntimeUnavailable, match="校验"):
        await control.switch("pi")
    assert control.describe()["effective_runtime"] == "legacy"

    broken = VALID_HANDSHAKE | {"protocol_version": "9.0"}
    broken["capabilities"] = dict(VALID_HANDSHAKE["capabilities"])
    bridge_pi = BridgePi(broken, {"status": "ok", "initialized": True})
    control = RuntimeControl.load(
        make_directory(tmp_path, {"qq": bridge_pi, "ilink": bridge_pi}),
        tmp_path / "agent-runtime.json",
    )
    with pytest.raises(RuntimeUnavailable, match="协议"):
        await control.switch("pi")
    assert control.describe()["effective_runtime"] == "legacy"
    assert not (tmp_path / "agent-runtime.json").exists()


async def test_protocol_handshake_requires_sdk_pin_and_capabilities(tmp_path):
    versions = VALID_HANDSHAKE | {"versions_match_pin": False}
    versions["capabilities"] = dict(VALID_HANDSHAKE["capabilities"])
    control = RuntimeControl.load(
        make_directory(tmp_path, {"qq": BridgePi(versions, {"status": "ok"}), "ilink": FakePi()}),
        tmp_path / "agent-runtime.json",
    )
    with pytest.raises(RuntimeUnavailable, match="SDK"):
        await control.switch("pi")

    missing = VALID_HANDSHAKE | {"capabilities": {"model_rpc": "model.complete"}}
    control = RuntimeControl.load(
        make_directory(tmp_path, {"qq": BridgePi(missing, {"status": "ok"}), "ilink": FakePi()}),
        tmp_path / "agent-runtime.json",
    )
    with pytest.raises(RuntimeUnavailable, match="tool.execute"):
        await control.switch("pi")


async def test_write_failure_keeps_previous_in_memory_state(tmp_path, monkeypatch):
    pi = {"qq": FakePi(), "ilink": FakePi()}
    control = RuntimeControl.load(make_directory(tmp_path, pi), tmp_path / "agent-runtime.json")
    previous = control.describe()

    def fail(*_args, **_kwargs):
        raise OSError("synthetic disk full")

    monkeypatch.setattr(runtime_control, "atomic_write", fail)
    with pytest.raises(RuntimeWriteError):
        await control.switch("pi")

    after = control.describe()
    assert after["configured_runtime"] == previous["configured_runtime"] == "legacy"
    assert after["effective_runtime"] == previous["effective_runtime"] == "legacy"
    assert after["previous_runtime"] == previous["previous_runtime"] == "legacy"
    assert all(service.bot.agent.runtime_mode == "legacy" for service in control.services.values())
    assert not (tmp_path / "agent-runtime.json").exists()


async def test_identical_legacy_channel_files_are_tolerated(tmp_path):
    write_json(tmp_path / "qq/agent-runtime.json", {"active": "pi"})
    write_json(tmp_path / "ilink/agent-runtime.json", {"active": "pi"})
    pi = {"qq": FakePi(), "ilink": FakePi()}

    control = RuntimeControl.load(
        make_directory(tmp_path, pi), tmp_path / "shared/agent-runtime.json"
    )

    assert control.configured_runtime == "pi"
    assert control.effective_runtime == "pi"
    assert all(service.bot.agent.runtime_mode == "pi" for service in control.services.values())


async def test_conflicting_legacy_channel_files_are_rejected(tmp_path):
    write_json(tmp_path / "qq/agent-runtime.json", {"active": "pi"})
    write_json(tmp_path / "ilink/agent-runtime.json", {"active": "legacy"})
    pi = {"qq": FakePi(), "ilink": FakePi()}

    with pytest.raises(RuntimeConflict, match="不一致"):
        RuntimeControl.load(make_directory(tmp_path, pi), tmp_path / "shared/agent-runtime.json")


async def test_restart_restores_persisted_pi_selection_even_when_channels_start_legacy(tmp_path):
    write_json(
        tmp_path / "shared/agent-runtime.json",
        {"active": "pi", "previous": "legacy", "configured": "pi", "effective": "pi"},
    )
    directory = make_directory(tmp_path, {"qq": FakePi(), "ilink": FakePi()})
    directory.services["qq"].bot.agent.runtime_mode = "legacy"
    directory.services["ilink"].bot.agent.runtime_mode = "legacy"

    control = RuntimeControl.load(directory, tmp_path / "shared/agent-runtime.json")

    assert control.configured_runtime == "pi"
    assert control.effective_runtime == "pi"
    assert control.previous_runtime == "legacy"
    assert all(service.bot.agent.runtime_mode == "pi" for service in control.services.values())


async def test_restart_falls_back_to_legacy_when_persisted_pi_is_unavailable(tmp_path):
    write_json(tmp_path / "shared/agent-runtime.json", {"active": "pi"})
    directory = make_directory(
        tmp_path,
        {"qq": FakePi(), "ilink": FakePi(available=False)},
    )

    control = RuntimeControl.load(directory, tmp_path / "shared/agent-runtime.json")

    assert control.configured_runtime == "pi"
    assert control.effective_runtime == "legacy"
    assert control.fallback_reason is not None
    assert "ilink" in control.fallback_reason
    assert all(service.bot.agent.runtime_mode == "legacy" for service in control.services.values())


async def test_unified_selection_wins_over_stale_legacy_channel_files(tmp_path):
    write_json(tmp_path / "qq/agent-runtime.json", {"active": "pi"})
    write_json(tmp_path / "ilink/agent-runtime.json", {"active": "pi"})
    pi = {"qq": FakePi(), "ilink": FakePi()}
    control = RuntimeControl.load(
        make_directory(tmp_path, pi), tmp_path / "shared/agent-runtime.json"
    )
    await control.switch("legacy")

    restarted = RuntimeControl.load(
        make_directory(tmp_path, pi), tmp_path / "shared/agent-runtime.json"
    )

    assert restarted.configured_runtime == "legacy"
    assert restarted.effective_runtime == "legacy"
    assert all(
        service.bot.agent.runtime_mode == "legacy" for service in restarted.services.values()
    )


async def test_legacy_rollback_updates_one_file_and_previous(tmp_path):
    pi = {"qq": FakePi(), "ilink": FakePi()}
    control = RuntimeControl.load(make_directory(tmp_path, pi), tmp_path / "agent-runtime.json")
    await control.switch("pi")

    result = await control.switch("legacy")

    assert result["configured_runtime"] == "legacy"
    assert result["effective_runtime"] == "legacy"
    assert result["previous_runtime"] == "pi"
    assert all(service.bot.agent.runtime_mode == "legacy" for service in control.services.values())
    payload = json.loads((tmp_path / "agent-runtime.json").read_text())
    assert payload["active"] == "legacy" and payload["previous"] == "pi"


async def test_gates_are_acquired_in_stable_sorted_order(tmp_path):
    order = []
    pi = {"qq": FakePi(), "ilink": FakePi()}
    control = RuntimeControl.load(
        make_directory(tmp_path, pi, names=("qq", "ilink"), order=order),
        tmp_path / "agent-runtime.json",
    )

    await control.switch("pi")

    assert order == ["ilink", "qq"]


async def test_concurrent_switches_use_one_gate_order_and_do_not_deadlock(tmp_path):
    order = []
    pi = {"qq": FakePi(), "ilink": FakePi()}
    control = RuntimeControl.load(
        make_directory(tmp_path, pi, names=("qq", "ilink"), order=order),
        tmp_path / "agent-runtime.json",
    )

    await asyncio.wait_for(
        asyncio.gather(control.switch("pi"), control.switch("legacy")),
        timeout=5,
    )

    assert order == ["ilink", "qq", "ilink", "qq"]
    assert control.describe()["effective_runtime"] in {"legacy", "pi"}


async def test_describe_reports_channel_worker_state(tmp_path):
    pi = {"qq": FakePi(), "ilink": FakePi()}
    control = RuntimeControl.load(make_directory(tmp_path, pi), tmp_path / "agent-runtime.json")

    view = control.describe()

    assert set(view) == {
        "configured_runtime",
        "effective_runtime",
        "previous_runtime",
        "fallback",
        "fallback_reason",
        "selection_file",
        "services",
    }
    for name in ("qq", "ilink"):
        service = view["services"][name]
        assert service["active"] == "legacy"
        assert service["configured"] == "legacy"
        assert service["legacy_available"] is True
        assert service["worker_available"] is True
        assert service["worker_active"] is False
        assert service["worker"]["available"] is True
        assert service["health"]["available"] is True
    assert view["selection_file"] == str(tmp_path / "agent-runtime.json")


async def test_invalid_runtime_and_missing_directory_are_rejected(tmp_path):
    control = RuntimeControl.load(make_directory(tmp_path), tmp_path / "agent-runtime.json")
    with pytest.raises(RuntimeConflict):
        await control.switch("other")
    with pytest.raises(ValueError):
        RuntimeControl.load(FakeDirectory({}), tmp_path / "agent-runtime.json")


async def test_admin_switch_always_forces_a_fresh_worker_handshake(tmp_path):
    pi = {"qq": FakePi(), "ilink": FakePi()}
    control = RuntimeControl.load(make_directory(tmp_path, pi), tmp_path / "agent-runtime.json")

    await control.switch("pi")
    assert all(runtime.validate_calls == 1 for runtime in pi.values())
    assert all(runtime.last_force is True for runtime in pi.values())

    await control.switch("pi")
    assert all(runtime.validate_calls == 2 for runtime in pi.values())
    assert all(runtime.last_force is True for runtime in pi.values())
    assert control.describe()["effective_runtime"] == "pi"
