"""One Legacy/Pi runtime selection shared by every channel service.

The control owns the unified ``agent-runtime.json`` selection file and the
``AgentRuntime.runtime_mode`` flag of each channel.  It deliberately does not
audit: the admin layer records the operator action around :meth:`switch`.

Safety rules:

* Both channel services are always switched together.  A mixed selection is a
  configuration conflict, never a per-channel preference.
* Legacy is always available.  Pi is only selected after every channel
  reports a usable worker and the handshake proves the protocol, SDK pin and
  capabilities.
* A failed validation, a busy channel or a failed selection write leaves the
  previous in-memory selection untouched.
* On Core restart :meth:`RuntimeControl.load` reads the same unified file.  If
  the persisted Pi selection is not available, the effective runtime falls
  back to Legacy while ``configured_runtime`` keeps the operator's choice and
  ``fallback_reason`` explains the difference.
"""

from __future__ import annotations

import inspect
import json
from collections.abc import Callable, Iterable, Mapping
from contextlib import AsyncExitStack
from pathlib import Path
from typing import Any, Literal, TypedDict, cast

from ..files import atomic_write, private_dir, read_private

Runtime = Literal["legacy", "pi"]

RUNTIMES: tuple[Runtime, Runtime] = ("legacy", "pi")
SUPPORTED_PROTOCOLS = frozenset({"1", "1.0"})
REQUIRED_CAPABILITIES = {"model_rpc": "model.complete", "tool_rpc": "tool.execute"}


class RuntimeControlError(RuntimeError):
    """Base class for runtime control failures."""


class RuntimeConflict(RuntimeControlError):
    """The channel selection files disagree or a file is malformed."""


class RuntimeBusy(RuntimeControlError):
    """A channel still accepts work or has jobs in flight."""


class RuntimeUnavailable(RuntimeControlError):
    """Pi was requested but its worker or protocol is not usable."""


class RuntimeWriteError(RuntimeControlError):
    """The unified selection file could not be persisted."""


class RuntimeServiceView(TypedDict):
    active: Runtime
    configured: Runtime
    legacy_available: bool
    worker_available: bool
    worker_active: bool
    worker: dict[str, Any] | None
    health: dict[str, Any] | None
    validation: dict[str, Any] | None
    pi: dict[str, Any] | None
    recent: list[dict[str, Any]]
    stats: dict[str, Any]
    observations: dict[str, Any] | None
    sdk_version: str | None
    active_runs: int
    max_concurrent_runs: int | None
    fallback: bool


class RuntimeSnapshot(TypedDict):
    configured_runtime: Runtime
    effective_runtime: Runtime
    previous_runtime: Runtime
    fallback: bool
    fallback_reason: str | None
    selection_file: str
    services: dict[str, RuntimeServiceView]


def _runtime(value: object, source: str) -> Runtime:
    if value not in RUNTIMES:
        raise RuntimeConflict(f"{source} 必须是 legacy 或 pi")
    return cast(Runtime, value)


async def _call(method: Callable[..., Any]) -> Any:
    result = method()
    if inspect.isawaitable(result):
        result = await result
    return result


class RuntimeControl:
    """Switch every channel between Legacy and Pi and persist one selection.

    ``path`` is the explicit shared selection file (normally
    ``state/agent-runtime.json``).  ``legacy_paths`` exists only to read and
    reject old per-channel files; new writes always use ``path``.
    """

    def __init__(
        self,
        directory: Any,
        path: Path,
        *,
        legacy_paths: Iterable[Path] | None = None,
        default_runtime: Runtime | None = None,
    ) -> None:
        services = getattr(directory, "services", None)
        if not isinstance(services, Mapping) or not services:
            raise ValueError("RuntimeControl 需要至少一个渠道服务")
        self.directory = directory
        self.services = dict(services)
        self.path = Path(path)
        self._legacy_candidates = self._resolve_legacy_paths(legacy_paths)
        self._configured, self._previous = self._resolve_selection(default_runtime)
        self._effective: Runtime = self._configured
        self._fallback_reason: str | None = None
        self._validations: dict[str, dict[str, Any]] = {}
        self._apply_initial()

    # ------------------------------------------------------------------
    # Startup and public state
    # ------------------------------------------------------------------
    @classmethod
    def load(
        cls,
        directory: Any,
        path: Path,
        *,
        legacy_paths: Iterable[Path] | None = None,
        default_runtime: Runtime | None = None,
    ) -> RuntimeControl:
        """Read the unified selection and set every channel, e.g. after restart."""
        return cls(
            directory,
            path,
            legacy_paths=legacy_paths,
            default_runtime=default_runtime,
        )

    @property
    def configured_runtime(self) -> Runtime:
        return self._configured

    @property
    def effective_runtime(self) -> Runtime:
        return self._effective

    @property
    def previous_runtime(self) -> Runtime:
        return self._previous

    @property
    def fallback_reason(self) -> str | None:
        return self._fallback_reason

    def describe(self) -> RuntimeSnapshot:
        """Return the persisted choice, the live mode and per-channel health."""
        services: dict[str, RuntimeServiceView] = {}
        for name in sorted(self.services):
            service = self.services[name]
            bot = getattr(service, "bot", None)
            agent = getattr(bot, "agent", None)
            metrics = getattr(bot, "runtime_metrics", None)
            mode = getattr(agent, "runtime_mode", self._effective)
            active = mode if mode in RUNTIMES else self._effective
            health = self._pi_status(service)
            recent = list(health.get("recent", [])) if isinstance(health, Mapping) else []
            services[name] = {
                "active": cast(Runtime, active),
                "configured": self._configured,
                "legacy_available": True,
                "worker_available": self._pi_available(service),
                "worker_active": bool(health and health.get("active")),
                "worker": health,
                "health": health,
                "validation": self._validations.get(name),
                "pi": health,
                "recent": recent,
                "stats": recent[0] if recent else {},
                "observations": metrics.describe() if metrics else None,
                "sdk_version": health.get("sdk_version") if isinstance(health, Mapping) else None,
                "active_runs": int(health.get("active_runs", 0))
                if isinstance(health, Mapping)
                else 0,
                "max_concurrent_runs": health.get("max_concurrent_runs")
                if isinstance(health, Mapping)
                else None,
                "fallback": active == "legacy" and self._configured == "pi",
            }
        return {
            "configured_runtime": self._configured,
            "effective_runtime": self._effective,
            "previous_runtime": self._previous,
            "fallback": self._effective != self._configured,
            "fallback_reason": self._fallback_reason,
            "selection_file": str(self.path),
            "services": services,
        }

    def restore(self) -> RuntimeSnapshot:
        """Re-apply the persisted selection to every channel."""
        self._apply_initial()
        return self.describe()

    # ------------------------------------------------------------------
    # Switching
    # ------------------------------------------------------------------
    async def switch(self, runtime: str) -> RuntimeSnapshot:
        """Switch both channels as one transaction.

        The selection file is written before any in-memory state changes.  A
        write failure therefore leaves both the file and the live mode on the
        previous value.
        """
        target = _runtime(runtime, "Runtime")
        async with AsyncExitStack() as stack:
            for name in sorted(self.services):
                await stack.enter_async_context(self.services[name].gate)
            self._ensure_idle()
            validations: dict[str, dict[str, Any]] = {}
            if target == "pi":
                for name in sorted(self.services):
                    validations[name] = await self._validate_pi(name, self.services[name])
            previous = self._previous if target == self._configured else self._configured
            payload = {
                "active": target,
                "previous": previous,
                "configured": target,
                "effective": target,
            }
            try:
                private_dir(self.path.parent)
                atomic_write(self.path, json.dumps(payload, separators=(",", ":")))
            except (OSError, ValueError) as error:
                raise RuntimeWriteError(f"无法写入 Runtime 选择文件：{self.path.name}") from error
            for service in self.services.values():
                service.bot.agent.runtime_mode = target
            self._configured = target
            self._previous = previous
            self._effective = target
            self._fallback_reason = None
            self._validations = validations
            return self.describe()

    # ------------------------------------------------------------------
    # Selection files
    # ------------------------------------------------------------------
    def _resolve_legacy_paths(self, provided: Iterable[Path] | None) -> list[Path]:
        if provided is not None:
            candidates = [Path(item) for item in provided]
        else:
            candidates = []
            for service in self.services.values():
                settings = getattr(getattr(service, "bot", None), "settings", None)
                data_dir = getattr(settings, "data_dir", None)
                if data_dir is not None:
                    candidates.append(Path(data_dir) / "agent-runtime.json")
        unified = self._path_key(self.path)
        seen: set[Path] = set()
        result: list[Path] = []
        for candidate in candidates:
            key = self._path_key(candidate)
            if key == unified or key in seen:
                continue
            seen.add(key)
            result.append(candidate)
        return sorted(result, key=str)

    @staticmethod
    def _path_key(path: Path) -> Path:
        try:
            return path.expanduser().resolve()
        except OSError:
            return path.expanduser().absolute()

    def _resolve_selection(self, default_runtime: Runtime | None) -> tuple[Runtime, Runtime]:
        # The unified file is canonical once it exists.  Per-channel files are
        # only a one-time migration source; otherwise a successful rollback
        # would leave stale per-channel choices that look like a conflict.
        unified = self._read_file(self.path)
        if unified is not None:
            configured, previous = unified
            return configured, previous or configured
        legacy: list[tuple[Runtime, Runtime | None]] = []
        for path in self._legacy_candidates:
            row = self._read_file(path)
            if row is not None:
                legacy.append(row)
        actives = {active for active, _ in legacy}
        if len(actives) > 1:
            raise RuntimeConflict("渠道 agent-runtime.json 选择不一致，拒绝静默合并")
        if actives:
            legacy_active = next(iter(actives))
            previous = next((item[1] for item in legacy if item[1] is not None), None)
            return legacy_active, previous or legacy_active
        if default_runtime is not None:
            configured = _runtime(default_runtime, "default_runtime")
        else:
            configured = self._settings_default()
        return configured, configured

    def _settings_default(self) -> Runtime:
        values: set[Runtime] = set()
        for service in self.services.values():
            settings = getattr(getattr(service, "bot", None), "settings", None)
            value = getattr(settings, "agent_runtime", None)
            if value is None:
                continue
            values.add(_runtime(value, "AGENT_RUNTIME"))
        if len(values) > 1:
            raise RuntimeConflict("渠道 AGENT_RUNTIME 配置不一致，拒绝静默选择")
        return values.pop() if values else "legacy"

    def _read_file(self, path: Path) -> tuple[Runtime, Runtime | None] | None:
        try:
            raw = read_private(path)
        except FileNotFoundError:
            return None
        except (OSError, ValueError) as error:
            raise RuntimeConflict(f"无法读取 Runtime 选择文件：{path.name}") from error
        try:
            data = json.loads(raw)
        except (TypeError, ValueError) as error:
            raise RuntimeConflict(f"Runtime 选择文件格式无效：{path.name}") from error
        if not isinstance(data, Mapping):
            raise RuntimeConflict(f"Runtime 选择文件格式无效：{path.name}")
        active = data.get("active")
        if active is None:
            raise RuntimeConflict(f"Runtime 选择文件缺少 active：{path.name}")
        configured = _runtime(active, f"{path.name} active")
        previous = data.get("previous")
        if previous is not None:
            previous = _runtime(previous, f"{path.name} previous")
        for field in ("configured", "effective"):
            if field in data:
                _runtime(data[field], f"{path.name} {field}")
        return configured, previous

    # ------------------------------------------------------------------
    # Startup application and Pi handshake
    # ------------------------------------------------------------------
    def _apply_initial(self) -> None:
        self._fallback_reason = None
        target = self._configured
        if target == "pi":
            unavailable = [
                name
                for name in sorted(self.services)
                if not self._pi_available(self.services[name])
            ]
            if unavailable:
                target = "legacy"
                self._fallback_reason = f"Pi Runtime 不可用：{', '.join(unavailable)}"
        self._effective = target
        for service in self.services.values():
            service.bot.agent.runtime_mode = target

    def _ensure_idle(self) -> None:
        busy: list[str] = []
        for name in sorted(self.services):
            service = self.services[name]
            reasons = []
            if not getattr(service, "accepting", False):
                reasons.append("accepting=false")
            if getattr(service, "jobs", None):
                reasons.append("jobs")
            if getattr(service, "inflight", None):
                reasons.append("inflight")
            if getattr(service, "workers", None):
                reasons.append("workers")
            if reasons:
                busy.append(f"{name}({','.join(reasons)})")
        if busy:
            raise RuntimeBusy("渠道仍有任务，拒绝切换 Runtime：" + "; ".join(busy))

    async def _validate_pi(self, name: str, service: Any) -> dict[str, Any]:
        agent = getattr(getattr(service, "bot", None), "agent", None)
        runtime = getattr(agent, "pi_runtime", None)
        if runtime is None:
            raise RuntimeUnavailable(f"{name} 未配置 Pi Runtime")
        if not self._pi_available(service):
            raise RuntimeUnavailable(f"{name} Pi Runtime 不可用：缺少 Node、脚本或依赖")
        validator = getattr(runtime, "validate", None)
        if callable(validator):
            try:
                result = await _call(lambda: validator(force=True))
            except Exception as error:
                raise RuntimeUnavailable(f"{name} Pi Runtime 校验失败") from error
            if result is True:
                return {"validated": True}
            if isinstance(result, Mapping) and result:
                return self._validate_payload(name, result)
            raise RuntimeUnavailable(f"{name} Pi Runtime 校验未返回有效结果")
        initializer = getattr(runtime, "initialize", None)
        checker = getattr(runtime, "health", None)
        if not (callable(initializer) and callable(checker)):
            bridge = getattr(runtime, "bridge", None)
            initializer = getattr(bridge, "initialize", None)
            checker = getattr(bridge, "health", None)
        if not (callable(initializer) and callable(checker)):
            raise RuntimeUnavailable(f"{name} Pi Runtime 未提供 validate 或初始化/健康检查")
        try:
            initialized = await _call(initializer)
            health = await _call(checker)
        except Exception as error:
            raise RuntimeUnavailable(f"{name} Pi Runtime 初始化失败") from error
        return self._check_handshake(name, initialized, health)

    def _validate_payload(self, name: str, payload: Mapping[str, Any]) -> dict[str, Any]:
        if payload.get("ok") is False or payload.get("available") is False:
            raise RuntimeUnavailable(f"{name} Pi Runtime 校验失败")
        if payload.get("status") in {"error", "failed", "unavailable"}:
            raise RuntimeUnavailable(f"{name} Pi Runtime 健康检查未通过")
        protocol = payload.get("protocol_version")
        if protocol is not None and str(protocol) not in SUPPORTED_PROTOCOLS:
            raise RuntimeUnavailable(f"{name} Pi 协议版本不兼容")
        if payload.get("versions_match_pin") is False:
            raise RuntimeUnavailable(f"{name} Pi SDK 版本与固定版本不一致")
        capabilities = payload.get("capabilities")
        if capabilities is not None:
            self._check_capabilities(name, capabilities)
        return {
            "validated": True,
            "protocol_version": str(protocol) if protocol is not None else None,
            "versions_match_pin": payload.get("versions_match_pin"),
        }

    def _check_handshake(self, name: str, initialized: Any, health: Any) -> dict[str, Any]:
        if not isinstance(initialized, Mapping):
            raise RuntimeUnavailable(f"{name} Pi 初始化响应无效")
        protocol = initialized.get("protocol_version")
        if protocol is None:
            raise RuntimeUnavailable(f"{name} Pi 初始化响应缺少协议版本")
        if str(protocol) not in SUPPORTED_PROTOCOLS:
            raise RuntimeUnavailable(f"{name} Pi 协议版本不兼容")
        if initialized.get("versions_match_pin") is False:
            raise RuntimeUnavailable(f"{name} Pi SDK 版本与固定版本不一致")
        capabilities = initialized.get("capabilities")
        if capabilities is None:
            raise RuntimeUnavailable(f"{name} Pi 初始化响应缺少 capabilities")
        self._check_capabilities(name, capabilities)
        if not isinstance(health, Mapping):
            raise RuntimeUnavailable(f"{name} Pi 健康检查响应无效")
        if health.get("status") != "ok":
            raise RuntimeUnavailable(f"{name} Pi 健康检查未通过")
        if health.get("initialized") is False:
            raise RuntimeUnavailable(f"{name} Pi Worker 尚未初始化")
        return {
            "validated": True,
            "protocol_version": str(protocol),
            "versions_match_pin": initialized.get("versions_match_pin"),
        }

    @staticmethod
    def _check_capabilities(name: str, capabilities: Any) -> None:
        if not isinstance(capabilities, Mapping):
            raise RuntimeUnavailable(f"{name} Pi capabilities 无效")
        for field, expected in REQUIRED_CAPABILITIES.items():
            if capabilities.get(field) != expected:
                raise RuntimeUnavailable(f"{name} Pi 缺少能力：{field}={expected}")
        if capabilities.get("cancel") is False:
            raise RuntimeUnavailable(f"{name} Pi 不支持取消")

    # ------------------------------------------------------------------
    # Worker inspection
    # ------------------------------------------------------------------
    @staticmethod
    def _pi_runtime(service: Any) -> Any:
        return getattr(getattr(getattr(service, "bot", None), "agent", None), "pi_runtime", None)

    @classmethod
    def _pi_available(cls, service: Any) -> bool:
        runtime = cls._pi_runtime(service)
        if runtime is None:
            return False
        try:
            value = getattr(runtime, "available", False)
            if callable(value):
                value = value()
        except Exception:
            return False
        return bool(value)

    @classmethod
    def _pi_status(cls, service: Any) -> dict[str, Any] | None:
        runtime = cls._pi_runtime(service)
        status = getattr(runtime, "status", None)
        if not callable(status):
            return None
        try:
            value = status()
        except Exception:
            return None
        if isinstance(value, Mapping):
            return dict(value)
        return None
