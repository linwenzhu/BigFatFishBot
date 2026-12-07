"""Pi Agent Core adapter: Python owns models, tools, budget and evidence."""

from __future__ import annotations

import asyncio
import json
import logging
import shutil
import time
from collections import deque
from collections.abc import Awaitable, Callable, Mapping, Sequence
from dataclasses import dataclass
from enum import Enum
from pathlib import Path
from typing import Any

from .bridge import BridgeError, BridgeTimeout, PiBridge

log = logging.getLogger(__name__)


class PiLimitError(RuntimeError):
    """A local Pi run limit was exceeded."""


class PiUnavailable(RuntimeError):
    """The worker or its script is not available."""


PI_PROTOCOL_VERSION = "1.0"
PI_PINNED_VERSION = "1.8.0"


def validate_handshake(
    info: object,
    health: object,
    *,
    pid: int | None,
    generation: int,
) -> dict[str, Any]:
    """Validate one Pi worker handshake and bind it to the live process.

    This is the single handshake gate shared by the admin ``validate`` path,
    Core restore (which validates on its first Pi task) and every new-worker
    handshake at task start.  Missing or differently-typed fields fail: no
    default is substituted for a field the worker did not report.

    The returned mapping is the binding result.  A caller must only mark the
    runtime ready after this function has accepted the handshake of the
    current Worker PID/generation.
    """
    if not isinstance(info, Mapping):
        raise PiUnavailable("Pi worker initialize response is invalid")
    if info.get("protocol_version") != PI_PROTOCOL_VERSION:
        raise PiUnavailable("Pi protocol version mismatch")
    if info.get("pi_agent_core_version") != PI_PINNED_VERSION:
        raise PiUnavailable("Pi agent core version mismatch")
    if info.get("pi_ai_version") != PI_PINNED_VERSION:
        raise PiUnavailable("Pi AI version mismatch")
    if info.get("versions_match_pin") is not True:
        raise PiUnavailable("Pi SDK version mismatch")
    capabilities = info.get("capabilities")
    if not isinstance(capabilities, Mapping):
        raise PiUnavailable("Pi worker capabilities missing")
    if capabilities.get("model_rpc") != "model.complete":
        raise PiUnavailable("Pi worker model RPC missing")
    if capabilities.get("tool_rpc") != "tool.execute":
        raise PiUnavailable("Pi worker tool RPC missing")
    if capabilities.get("cancel") is not True:
        raise PiUnavailable("Pi worker cancellation missing")
    if not isinstance(health, Mapping):
        raise PiUnavailable("Pi worker health response is invalid")
    if health.get("status") != "ok":
        raise PiUnavailable("Pi worker health check failed")
    if health.get("initialized") is not True:
        raise PiUnavailable("Pi worker is not initialized")
    if health.get("shutting_down") is not False:
        raise PiUnavailable("Pi worker is shutting down")
    if isinstance(pid, bool) or not isinstance(pid, int) or pid <= 0:
        raise PiUnavailable("Pi worker PID is not bound")
    if isinstance(generation, bool) or not isinstance(generation, int) or generation < 1:
        raise PiUnavailable("Pi worker generation is not bound")
    return {
        "pid": pid,
        "generation": generation,
        "protocol_version": PI_PROTOCOL_VERSION,
        "pi_agent_core_version": PI_PINNED_VERSION,
        "pi_ai_version": PI_PINNED_VERSION,
        "versions_match_pin": True,
    }


class PiRunStatus(str, Enum):
    COMPLETED = "completed"
    FAILED = "failed"
    TIMEOUT = "timeout"
    CANCELLED = "cancelled"


class PiFailureStage(str, Enum):
    STARTUP = "startup"
    HANDSHAKE = "handshake"
    EXECUTION = "execution"
    SHUTDOWN = "shutdown"


@dataclass(frozen=True)
class PiRunResult:
    status: str
    stop_reason: str = ""
    model_calls: int = 0
    tool_calls: int = 0
    model_attempts: int = 0
    tool_attempts: int = 0
    input_tokens: int = 0
    output_tokens: int = 0
    elapsed_ms: int = 0
    events: tuple[dict, ...] = ()
    error: str | None = None
    failure_stage: str | None = None
    configured_runtime: str = "pi"
    executed_runtime: str = "pi"
    fallback: bool = False
    fallback_reason: str | None = None
    tool_success_count: int = 0


def pi_messages_to_chat(messages: Sequence[Mapping[str, Any]]) -> list[dict]:
    """Convert Pi transcript messages into the Core's Chat Completions shape.

    Thinking blocks are deliberately dropped: they must never enter history,
    logs or quality data. Only user-visible text, tool calls and tool results
    cross the bridge back into the model.
    """
    converted: list[dict] = []
    for message in messages:
        if not isinstance(message, Mapping):
            continue
        role = message.get("role")
        content = message.get("content")
        if role == "system":
            text = _text(content)
            if text:
                converted.append({"role": "system", "content": text})
        elif role == "user":
            text = _text(content)
            if text:
                converted.append({"role": "user", "content": text})
        elif role == "assistant":
            text = _text(content)
            calls = []
            if isinstance(content, list):
                for block in content:
                    if isinstance(block, Mapping) and block.get("type") == "toolCall":
                        name = block.get("name")
                        arguments = block.get("arguments")
                        if isinstance(name, str) and isinstance(arguments, Mapping):
                            calls.append(
                                {
                                    "id": str(block.get("id") or ""),
                                    "type": "function",
                                    "function": {
                                        "name": name,
                                        "arguments": json.dumps(
                                            arguments, ensure_ascii=False, separators=(",", ":")
                                        ),
                                    },
                                }
                            )
            row: dict[str, Any] = {"role": "assistant", "content": text or None}
            if calls:
                row["tool_calls"] = calls
            if text or calls:
                converted.append(row)
        elif role == "toolResult":
            text = _text(content)
            converted.append(
                {
                    "role": "tool",
                    "tool_call_id": str(message.get("toolCallId") or ""),
                    "content": text,
                }
            )
    return converted


def _text(content: Any) -> str:
    if isinstance(content, str):
        return content
    if isinstance(content, list):
        return "\n".join(
            str(block.get("text", ""))
            for block in content
            if isinstance(block, Mapping) and block.get("type") == "text"
        )
    return ""


def completion_payload(completion, model_name: str) -> dict:
    return {
        "text": completion.text,
        "tool_calls": [
            {"id": call.id, "name": call.name, "arguments": call.arguments}
            for call in completion.tool_calls
        ],
        "usage": {"input": completion.prompt_tokens, "output": completion.completion_tokens},
        "model": completion.model_version or model_name,
        "finish_reason": completion.finish_reason or "stop",
    }


class PiRuntime:
    """One long-lived Pi worker; each run gets isolated Pi state."""

    def __init__(self, settings):
        self.settings = settings
        script = settings.pi_worker_script
        self.script = Path(script).expanduser() if script else None
        self.bridge = (
            PiBridge(
                self.script,
                command=settings.pi_worker_command,
                timeout=settings.agent_timeout + 5,
                auto_restart=True,
                stderr="capture",
                worker_env={"PI_WORKER_MAX_ACTIVE_RUNS": str(settings.pi_max_concurrent_runs)},
            )
            if self.script
            else None
        )
        self._started = False
        self._info: dict[str, Any] | None = None
        self._health: dict[str, Any] | None = None
        self._validation: dict[str, Any] | None = None
        self._validated_identity: tuple[int | None, int] | None = None
        self._handshake_lock = asyncio.Lock()
        self._validated_at: float | None = None
        self._initialized_pid: int | None = None
        self._worker_generation = 0
        self._starting = False
        self.last_runs: deque[PiRunResult] = deque(maxlen=20)
        self._closed = False

    @property
    def available(self) -> bool:
        return bool(
            self.bridge
            and self.script
            and self.script.is_file()
            and shutil.which(self.settings.pi_worker_command)
        )

    async def validate(self, *, force: bool = False) -> dict[str, Any]:
        """Bind the handshake to the current Worker process, not a stale one.

        The starting flag covers the whole start/initialize/health sequence.
        It is cleared on cache use, success, every failure and cancellation so
        a broken or interrupted handshake can never leave the runtime stuck in
        ``starting``.
        """
        if not self.available or self.bridge is None:
            raise PiUnavailable("Pi worker unavailable")
        async with self._handshake_lock:
            self._starting = True
            try:
                await self.bridge.start()
                bridge = self.bridge.status()
                if not bridge.running or bridge.pid is None:
                    raise PiUnavailable("Pi worker is not running")
                identity = (bridge.pid, bridge.restarts)
                if not force and self._info is not None and self._validated_identity == identity:
                    return {
                        **self._info,
                        "health": self._health,
                        "validation": self._validation,
                    }
                previous_identity = self._validated_identity
                previous_generation = self._worker_generation
                # A new process/generation must never inherit the old Info/Health.
                self._info = None
                self._health = None
                self._validation = None
                self._validated_identity = None
                self._initialized_pid = None
                self._started = False
                info = await self.bridge.initialize()
                health = await self.bridge.health()
                current = self.bridge.status()
                if not current.running or current.pid is None:
                    raise PiUnavailable("Pi worker exited during handshake")
                current_identity = (current.pid, current.restarts)
                if current_identity != identity:
                    raise PiUnavailable("Pi worker restarted during handshake")
                generation = (
                    previous_generation
                    if previous_identity == current_identity
                    else previous_generation + 1
                )
                validation = validate_handshake(
                    info,
                    health,
                    pid=current.pid,
                    generation=generation,
                )
                self._info = dict(info)
                self._health = dict(health)
                self._validation = validation
                self._validated_identity = current_identity
                self._initialized_pid = current.pid
                self._worker_generation = validation["generation"]
                self._validated_at = time.time()
                self._started = True
                return {**self._info, "health": self._health, "validation": validation}
            except BaseException:
                # Cancellation and every failure drop the partial handshake.
                self._info = None
                self._health = None
                self._validation = None
                self._validated_identity = None
                self._initialized_pid = None
                self._started = False
                raise
            finally:
                self._starting = False

    async def plan(
        self,
        *,
        run_id: str,
        messages: Sequence[Mapping[str, Any]],
        tools: Sequence[Mapping[str, Any]],
        model_complete: Callable[
            [Sequence[Mapping[str, Any]], Sequence[Mapping[str, Any]], int], Awaitable[dict]
        ],
        tool_execute: Callable[[str, Mapping[str, Any]], Awaitable[dict]],
        max_model_calls: int,
        max_tool_calls: int,
        max_tokens: int,
        configured_runtime: str = "pi",
        on_start: Callable[[], None] | None = None,
    ) -> PiRunResult:
        if not self.available or self.bridge is None:
            raise PiUnavailable("Pi worker unavailable")
        started = time.perf_counter()
        events: list[dict] = []
        model_calls = 0
        tool_calls = 0
        model_attempts = 0
        tool_attempts = 0
        tool_success = 0
        input_tokens = 0
        output_tokens = 0
        cancelled = False
        stage = PiFailureStage.STARTUP.value

        def observe_start() -> None:
            nonlocal on_start
            if on_start is not None:
                callback, on_start = on_start, None
                callback()

        async def model_handler(params: Mapping[str, Any]) -> dict:
            nonlocal model_calls, model_attempts, input_tokens, output_tokens
            observe_start()
            model_attempts += 1
            model_calls += 1
            if model_calls > max_model_calls:
                return {"error": "model_calls_limit"}
            try:
                result = await model_complete(
                    params.get("messages", []),
                    params.get("tools", tools),
                    int(params.get("max_tokens", max_tokens)),
                )
                usage = result.get("usage") if isinstance(result, Mapping) else None
                if isinstance(usage, Mapping):
                    input_tokens += int(usage.get("input", 0) or 0)
                    output_tokens += int(usage.get("output", 0) or 0)
                return result
            except asyncio.CancelledError:
                raise
            except Exception as error:
                log.warning("pi_model_failed", extra={"error_type": type(error).__name__})
                return {"error": "model_unavailable"}

        async def tool_handler(params: Mapping[str, Any]) -> dict:
            nonlocal tool_calls, tool_attempts, tool_success
            observe_start()
            tool_attempts += 1
            tool_calls += 1
            name = params.get("name")
            if not isinstance(name, str):
                return {"error": "invalid_tool"}
            if tool_calls > max_tool_calls:
                return {"error": "tool_calls_limit"}
            try:
                result = await tool_execute(name, params.get("arguments") or {})
                if isinstance(result, Mapping) and result.get("is_error") is not True:
                    tool_success += 1
                return result
            except asyncio.CancelledError:
                raise
            except Exception as error:
                log.warning("pi_tool_failed", extra={"error_type": type(error).__name__})
                return {"error": "tool_failed"}

        def on_event(event: Mapping[str, Any]) -> None:
            if len(events) >= 128:
                return
            kind = event.get("type")
            if kind == "agent_start":
                observe_start()
            if kind not in {
                "agent_start",
                "agent_end",
                "turn_start",
                "turn_end",
                "tool_execution_start",
                "tool_execution_end",
                "error",
            }:
                return
            row = {"type": kind}
            for key in ("toolName", "toolCallId", "isError"):
                if key in event:
                    row[key] = event[key]
            events.append(row)

        try:
            await self.validate()
            stage = PiFailureStage.EXECUTION.value
            result = await self.bridge.run_agent(
                {
                    "run_id": run_id,
                    "messages": list(messages),
                    "tools": list(tools),
                    "max_tokens": max_tokens,
                    "limits": {
                        "max_model_calls": max_model_calls,
                        "max_tool_calls": max_tool_calls,
                        "timeout_ms": round(self.settings.agent_timeout * 1000),
                    },
                },
                {"model.complete": model_handler, "tool.execute": tool_handler},
                timeout=self.settings.agent_timeout,
                on_event=on_event,
            )
        except (BridgeTimeout, TimeoutError):
            result = {"status": "timeout", "error": "timeout"}
        except asyncio.CancelledError:
            cancelled = True
            result = {"status": "cancelled", "error": "cancelled"}
        except (BridgeError, OSError) as error:
            result = {"status": "error", "error": type(error).__name__}
        elapsed = round((time.perf_counter() - started) * 1000)
        raw_status = (
            str(result.get("status", "failed")) if isinstance(result, Mapping) else "failed"
        )
        if raw_status not in {item.value for item in PiRunStatus}:
            raw_status = PiRunStatus.FAILED.value
        outcome = PiRunResult(
            status=raw_status,
            stop_reason=str(result.get("stop_reason", "")) if isinstance(result, Mapping) else "",
            model_calls=model_calls,
            tool_calls=tool_calls,
            model_attempts=model_attempts,
            tool_attempts=tool_attempts,
            input_tokens=input_tokens,
            output_tokens=output_tokens,
            elapsed_ms=elapsed,
            events=tuple(events),
            error=str(result.get("error"))
            if isinstance(result, Mapping) and result.get("error")
            else None,
            failure_stage=stage if raw_status != PiRunStatus.COMPLETED.value else None,
            configured_runtime=configured_runtime,
            executed_runtime="pi",
            tool_success_count=tool_success,
        )
        self.last_runs.append(outcome)
        # A cancelled task must never reach the Worker again.  In particular it
        # must not probe health, because that request can lazily restart a
        # crashed Worker.  A crashed Worker restarts on the next valid task's
        # validate() or an explicit admin validate only.
        if cancelled:
            raise asyncio.CancelledError
        await self._refresh_health_if_alive()
        return outcome

    async def _refresh_health_if_alive(self) -> None:
        """Refresh cached health only for the still-bound, live Worker."""
        bridge = self.bridge
        if bridge is None:
            return
        before = bridge.status()
        identity = (before.pid, before.restarts)
        if (
            not before.running
            or before.pid is None
            or self._validated_identity is None
            or identity != self._validated_identity
        ):
            return
        try:
            health = await bridge.health_existing(before.pid, before.restarts)
        except (BridgeError, OSError):
            return
        after = bridge.status()
        if not after.running or (after.pid, after.restarts) != self._validated_identity:
            return
        if isinstance(health, Mapping):
            self._health = dict(health)

    def status(self) -> dict:
        bridge = self.bridge.status() if self.bridge else None
        bridge_running = bool(bridge and bridge.running)
        identity = (bridge.pid, bridge.restarts) if bridge else None
        # Cached Info/Health belongs to one exact Worker PID/generation.  Once
        # that process is gone the handshake is stale, even if the fields are
        # still present in memory.
        bound = bool(
            bridge_running
            and self._info is not None
            and self._validated_identity is not None
            and identity == self._validated_identity
        )
        info = self._info if bound and isinstance(self._info, Mapping) else {}
        health = self._health if bound and isinstance(self._health, Mapping) else {}
        if not self.available:
            state = "disabled"
        elif self._closed or not bridge_running:
            state = "stopped"
        elif self._starting or not bound:
            state = "starting"
        elif bridge and bridge.last_error:
            state = "failed"
        elif (
            health.get("status") != "ok"
            or health.get("initialized") is not True
            or health.get("shutting_down") is not False
        ):
            state = "degraded"
        else:
            state = "ready"
        return {
            "available": self.available,
            "active": bound and not self._closed,
            "running": bridge_running,
            "pid": bridge.pid if bridge else None,
            "sdk_version": info.get("pi_agent_core_version"),
            "protocol_version": info.get("protocol_version"),
            "initialized": bound,
            "initialized_pid": self._initialized_pid if bound else None,
            "worker_generation": self._worker_generation,
            "validated_at": self._validated_at if bound else None,
            "health": state,
            "worker_health": health.get("status"),
            "health_state": state,
            "health_updated_at": self._validated_at if bound else None,
            "active_runs": self.bridge.active_runs if self.bridge else 0,
            "max_concurrent_runs": health.get(
                "max_active_runs", self.settings.pi_max_concurrent_runs
            ),
            "restarts": bridge.restarts if bridge else 0,
            "stale_handshake": self._validated_identity is not None and not bound,
            "last_error": bridge.last_error if bridge else None,
            "recent": [
                {
                    "status": item.status,
                    "stop_reason": item.stop_reason,
                    "model_calls": item.model_calls,
                    "tool_calls": item.tool_calls,
                    "model_attempts": item.model_attempts,
                    "tool_attempts": item.tool_attempts,
                    "input_tokens": item.input_tokens,
                    "output_tokens": item.output_tokens,
                    "elapsed_ms": item.elapsed_ms,
                    "error": item.error,
                    "configured_runtime": item.configured_runtime,
                    "executed_runtime": item.executed_runtime,
                    "fallback": item.fallback,
                    "fallback_reason": item.fallback_reason,
                    "tool_success_count": item.tool_success_count,
                    "failure_stage": item.failure_stage,
                    "events": list(item.events),
                }
                for item in reversed(self.last_runs)
            ],
        }

    def record_legacy(
        self,
        *,
        run_id: str,
        reason: str,
        model_attempts: int = 0,
        tool_attempts: int = 0,
        tool_success_count: int = 0,
        input_tokens: int = 0,
        output_tokens: int = 0,
        elapsed_ms: int = 0,
    ) -> None:
        """Record a completed Legacy fallback instead of only the failed Pi attempt."""
        self.last_runs.append(
            PiRunResult(
                status="completed",
                stop_reason="legacy_fallback",
                model_attempts=model_attempts,
                tool_attempts=tool_attempts,
                tool_success_count=tool_success_count,
                input_tokens=input_tokens,
                output_tokens=output_tokens,
                elapsed_ms=elapsed_ms,
                configured_runtime="pi",
                executed_runtime="legacy",
                fallback=True,
                fallback_reason=reason,
            )
        )

    async def close(self) -> None:
        if self._closed:
            return
        self._closed = True
        if self.bridge:
            await self.bridge.close()
        self._info = None
        self._health = None
        self._validation = None
        self._validated_identity = None
        self._initialized_pid = None
        self._validated_at = None
        self._started = False
