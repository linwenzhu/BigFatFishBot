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


class PiRunStatus(str, Enum):
    COMPLETED = "completed"
    FAILED = "failed"
    TIMEOUT = "timeout"
    CANCELLED = "cancelled"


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

    async def validate(self) -> dict[str, Any]:
        """Initialize and health-check the Worker before a Runtime switch."""
        if not self.available or self.bridge is None:
            raise PiUnavailable("Pi worker unavailable")
        await self.bridge.start()
        self._info = await self.bridge.initialize()
        self._health = await self.bridge.health()
        if not self._info.get("versions_match_pin"):
            raise PiUnavailable("Pi SDK version mismatch")
        if self._health.get("status") != "ok":
            raise PiUnavailable("Pi worker health check failed")
        self._started = True
        return {**self._info, "health": self._health}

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
    ) -> PiRunResult:
        if not self.available or self.bridge is None:
            raise PiUnavailable("Pi worker unavailable")
        started = time.perf_counter()
        events: list[dict] = []
        model_calls = 0
        tool_calls = 0
        model_attempts = 0
        tool_attempts = 0
        input_tokens = 0
        output_tokens = 0
        cancelled = False

        async def model_handler(params: Mapping[str, Any]) -> dict:
            nonlocal model_calls, model_attempts, input_tokens, output_tokens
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
            nonlocal tool_calls, tool_attempts
            tool_attempts += 1
            tool_calls += 1
            name = params.get("name")
            if not isinstance(name, str):
                return {"error": "invalid_tool"}
            if tool_calls > max_tool_calls:
                return {"error": "tool_calls_limit"}
            try:
                return await tool_execute(name, params.get("arguments") or {})
            except asyncio.CancelledError:
                raise
            except Exception as error:
                log.warning("pi_tool_failed", extra={"error_type": type(error).__name__})
                return {"error": "tool_failed"}

        def on_event(event: Mapping[str, Any]) -> None:
            if len(events) >= 128:
                return
            kind = event.get("type")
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
            await self.bridge.start()
            if self._info is None:
                self._info = await self.bridge.initialize()
            self._started = True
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
        )
        self.last_runs.append(outcome)
        try:
            self._health = await self.bridge.health()
        except (BridgeError, OSError):
            pass
        if cancelled:
            raise asyncio.CancelledError
        return outcome

    def status(self) -> dict:
        bridge = self.bridge.status() if self.bridge else None
        info = self._info or {}
        health = self._health or {}
        return {
            "available": self.available,
            "active": self._started and not self._closed,
            "running": bool(bridge and bridge.running),
            "pid": bridge.pid if bridge else None,
            "sdk_version": info.get("pi_agent_core_version"),
            "protocol_version": info.get("protocol_version"),
            "initialized": bool(info),
            "health": health.get("status"),
            "active_runs": health.get("active_runs", 0),
            "max_concurrent_runs": health.get(
                "max_active_runs", self.settings.pi_max_concurrent_runs
            ),
            "restarts": bridge.restarts if bridge else 0,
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
                    "events": list(item.events),
                }
                for item in reversed(self.last_runs)
            ],
        }

    async def close(self) -> None:
        self._closed = True
        if self.bridge:
            await self.bridge.close()
