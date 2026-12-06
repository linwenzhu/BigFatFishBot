"""Tiny stdlib-only Pi worker used by tests/test_pi_bridge.py.

It speaks the protocol documented in bigfatfish.agent.bridge: newline
delimited JSON-RPC 2.0 on stdin/stdout, logs only on stderr, one process
for many requests.  It can pretend to run an agent, ask the host for
model/tool calls, emit events, hang, crash, or corrupt its own stream.
"""

from __future__ import annotations

import json
import os
import sys
import time
from pathlib import Path
from typing import Any

HELD: list[tuple[Any, dict[str, Any]]] = []
PENDING: dict[int, dict[str, Any]] = {}
GROUPS: dict[Any, dict[str, Any]] = {}
RUNS: dict[str, dict[str, Any]] = {}
NEXT_ID = 1000


def send(payload: Any) -> None:
    sys.stdout.write(json.dumps(payload, ensure_ascii=False) + "\n")
    sys.stdout.flush()


def result(request_id: Any, value: Any) -> None:
    send({"jsonrpc": "2.0", "id": request_id, "result": value})


def error(request_id: Any, code: int, message: str) -> None:
    send({"jsonrpc": "2.0", "id": request_id, "error": {"code": code, "message": message}})


def notify(method: str, params: Any) -> None:
    send({"jsonrpc": "2.0", "method": method, "params": params})


def host_request(
    method: str,
    params: dict[str, Any],
    *,
    agent_id: Any,
    run_id: str,
    expected: int,
) -> None:
    global NEXT_ID
    request_id = NEXT_ID
    NEXT_ID += 1
    PENDING[request_id] = {"agent_id": agent_id, "run_id": run_id}
    group = GROUPS.get(agent_id)
    if group is None:
        GROUPS[agent_id] = {
            "expected": expected,
            "results": [],
            "run_id": run_id,
        }
    send({"jsonrpc": "2.0", "id": request_id, "method": method, "params": params})


def finish_group(agent_id: Any) -> None:
    group = GROUPS.pop(agent_id)
    result(
        agent_id,
        {
            "run_id": group["run_id"],
            "text": "done",
            "results": group["results"],
        },
    )


def run_agent(request_id: Any, params: dict[str, Any]) -> None:
    run_id = str(params.get("run_id", ""))
    mode = str(params.get("mode", "normal"))
    notify("agent.event", {"run_id": run_id, "event": "started", "mode": mode})
    if mode == "hang":
        RUNS[run_id] = {"id": request_id, "mode": mode}
        return
    if mode == "wait_cancel":
        RUNS[run_id] = {
            "id": request_id,
            "mode": mode,
            "marker": params.get("marker"),
        }
        return
    if mode == "crash":
        os._exit(7)
    if mode == "malformed":
        sys.stdout.write("this-is-not-json\n")
        sys.stdout.flush()
        return
    if mode == "oversized":
        blob = "x" * (2 * 1024 * 1024 + 64)
        sys.stdout.write(json.dumps({"jsonrpc": "2.0", "id": request_id, "result": blob}) + "\n")
        sys.stdout.flush()
        return
    if mode == "non_object":
        send([1, 2, 3])
        return
    if mode == "bad_response":
        send({"jsonrpc": "2.0", "id": request_id})
        return
    if mode == "invalid_method":
        send({"jsonrpc": "2.0", "id": 9999, "method": "not a method", "params": {}})
        return
    if mode == "tool":
        host_request(
            "tool.execute",
            {"run_id": run_id, "tool": "lookup", "args": {"query": "fish"}},
            agent_id=request_id,
            run_id=run_id,
            expected=1,
        )
        return
    if mode == "model_tool":
        host_request(
            "model.complete",
            {"run_id": run_id, "prompt": "hello", "purpose": "model"},
            agent_id=request_id,
            run_id=run_id,
            expected=2,
        )
        host_request(
            "tool.execute",
            {"run_id": run_id, "tool": "lookup", "purpose": "tool"},
            agent_id=request_id,
            run_id=run_id,
            expected=2,
        )
        return
    if mode == "unknown_request":
        host_request(
            "system.exec",
            {"run_id": run_id, "command": "should-never-run"},
            agent_id=request_id,
            run_id=run_id,
            expected=1,
        )
        return
    if mode == "event":
        notify("agent.event", {"run_id": run_id, "event": "tick", "n": 1})
        notify("agent.event", {"run_id": run_id, "event": "tick", "n": 2})
        result(request_id, {"run_id": run_id, "text": "evented"})
        return
    result(request_id, {"run_id": run_id, "text": "done", "echo": params})


def cancel(params: dict[str, Any]) -> None:
    run_id = str(params.get("run_id", ""))
    run = RUNS.pop(run_id, None)
    marker = params.get("marker") or (run or {}).get("marker")
    if marker:
        Path(str(marker)).write_text("cancelled\n", encoding="utf-8")
    if run is not None and run.get("mode") == "wait_cancel":
        result(run["id"], {"run_id": run_id, "cancelled": True})


def handle_host_request(request_id: Any, method: str, params: dict[str, Any]) -> None:
    if method == "worker.initialize":
        result(
            request_id,
            {
                "ok": True,
                "protocol": 1,
                "pid": os.getpid(),
                "env_keys": sorted(os.environ),
            },
        )
        return
    if method == "worker.health":
        result(request_id, {"ok": True, "pid": os.getpid()})
        return
    if method == "worker.log":
        sys.stderr.write("worker log line\n")
        sys.stderr.flush()
        result(request_id, {"ok": True})
        return
    if method == "worker.shutdown":
        result(request_id, {"ok": True})
        return
    if method == "worker.crash":
        os._exit(9)
    if method == "worker.error":
        error(request_id, -32042, "synthetic worker failure")
        return
    if method == "echo":
        if params.get("hold"):
            HELD.append((request_id, params))
            return
        delay = float(params.get("delay", 0))
        if delay:
            time.sleep(delay)
        result(request_id, {"value": params.get("value"), "pid": os.getpid()})
        return
    if method == "release":
        released = []
        for held_id, held_params in reversed(HELD):
            released.append(held_params.get("value"))
            result(held_id, {"value": held_params.get("value")})
        HELD.clear()
        result(request_id, {"released": released})
        return
    if method == "agent.run":
        run_agent(request_id, params)
        return
    error(request_id, -32601, f"unknown method {method}")


def handle_host_response(message: dict[str, Any]) -> None:
    request_id = message["id"]
    entry = PENDING.pop(request_id, None)
    if entry is None:
        return
    group = GROUPS[entry["agent_id"]]
    group["results"].append(
        {
            "id": request_id,
            "result": message.get("result"),
            "error": message.get("error"),
        }
    )
    if len(group["results"]) >= group["expected"]:
        finish_group(entry["agent_id"])


def main() -> int:
    for raw in sys.stdin.buffer:
        try:
            message = json.loads(raw.decode("utf-8"))
        except (UnicodeDecodeError, json.JSONDecodeError):
            continue
        if not isinstance(message, dict):
            continue
        if "method" in message:
            if "id" in message:
                params = message.get("params")
                handle_host_request(
                    message["id"],
                    str(message["method"]),
                    params if isinstance(params, dict) else {},
                )
            elif message["method"] == "agent.cancel":
                params = message.get("params")
                cancel(params if isinstance(params, dict) else {})
        elif "id" in message:
            handle_host_response(message)
    return 0


if __name__ == "__main__":
    raise SystemExit(main())
