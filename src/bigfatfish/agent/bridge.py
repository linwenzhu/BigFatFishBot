"""Bidirectional JSON-RPC 2.0 bridge for a long-lived Pi worker process.

Protocol assumptions (the Node "Pi" worker owns this contract)
---------------------------------------------------------------
The bridge starts **one** worker process and keeps it alive for many
requests.  Both sides speak newline-delimited JSON-RPC 2.0 over UTF-8
standard streams.  Worker stdout carries protocol messages only; worker
logs belong on stderr, which this bridge either discards or keeps as a
bounded tail for diagnostics.  A single line must stay within
``MAX_LINE_BYTES`` (2 MiB by default).  Nothing read from the worker is
ever evaluated as code; the only executable path is a handler callable
explicitly registered by the caller.

Host -> worker requests
    ``worker.initialize``  one-time handshake (result and payload are
                           worker-defined; the bridge does not interpret it)
    ``worker.health``      liveness probe
    ``worker.shutdown``    optional graceful stop request
    ``agent.run``          run one agent turn; params normally include
                           ``run_id``, the conversation input, and model or
                           tool configuration.  Only the matching
                           ``agent.run`` response carries the final result.
    ``agent.cancel``       *notification*, not a request, sent when a run is
                           terminated (caller cancellation, timeout, worker
                           timeout/cancel, worker crash, or bridge close).
                           Params include the ``run_id``.

Worker -> host requests (answered concurrently by the bridge)
    ``model.complete``     params include ``run_id`` and the model request.
                           The caller's handler returns the completion.
    ``tool.execute``       params include ``run_id`` and the tool request.
                           The caller's handler returns the tool result.

    Both methods are run-scoped: they are answered with JSON-RPC ``-32602``
    when the ``run_id`` is unknown, the run is no longer active, or the run's
    deadline (a monotonic instant derived from its timeout) has passed.  A
    rejected callback never invokes the caller's handler.

Worker -> host notifications
    ``agent.event``        progress/log/stream item for ``agent.run``.  Params
                           include ``run_id`` and worker-defined event data.
                           Events are informational; they never terminate the
                           run.

Run lifecycle
    Each ``run_agent`` call owns a private context: its handler map, event
    hook, state (``active``/``cancelling``/``closed``), in-flight callback
    tasks and absolute monotonic deadline.  Callback requests are refused once
    the run leaves the ``active`` state.  User cancellation, Python request
    timeout, worker-reported timeout/cancel, worker errors and crashes, and
    ``close()`` all converge on one internal ``_terminate_run`` helper that
    stops admission, best-effort notifies the worker, cancels every registered
    in-flight callback task, and drops the context.  Runs are isolated:
    terminating one run never cancels another run's callbacks.  Once a run is
    terminated the bridge neither retries it nor refunds any model budget.

IDs are bridge-generated integers for host requests and worker-generated
integers or strings for worker requests.  A response resolves exactly one
pending future.  A response whose id is unknown (for example a late reply
after a timeout) is ignored.  A malformed or oversized line is a protocol
violation: all pending futures fail, the worker is terminated, and the next
request lazily restarts it when ``auto_restart`` is enabled.

``agent.run`` stays pending while the worker asks the host to execute
``model.complete``/``tool.execute`` calls.  The reader loop therefore
schedules every incoming worker request as its own task; it never waits for
a handler before reading the next line.  That is what prevents the classic
deadlock where ``agent.run`` waits for a tool result that the host will
only produce after reading the next line.

Example
-------
::

    async def complete(params):
        return {"text": "..."}

    async def tool(params):
        return {"ok": True}

    bridge = PiBridge("worker/pi-worker.js", command="node")
    await bridge.start()
    try:
        result = await bridge.run_agent(
            {"input": "hello"},
            {"model.complete": complete, "tool.execute": tool},
            timeout=120,
            on_event=lambda event: print(event),
        )
    finally:
        await bridge.close()

Security assumptions
--------------------
* The worker command is executed without a shell, so message content can
  never be interpreted by a shell.
* The child environment is restricted to ``PATH``/``HOME``/``LANG``/
  ``TMPDIR``.  API keys and other ambient secrets are deliberately not
  inherited.
* Outgoing messages are validated as JSON-RPC; incoming messages are
  validated for shape, method syntax, id type and size.  Unknown worker
  request methods receive JSON-RPC ``-32601`` rather than being dispatched.
"""

from __future__ import annotations

import asyncio
import inspect
import itertools
import json
import os
import re
from collections.abc import Awaitable, Callable, Mapping, Sequence
from dataclasses import dataclass, field
from pathlib import Path
from typing import Any, Literal

MAX_LINE_BYTES = 2 * 1024 * 1024
MAX_STDERR_BYTES = 8192
DEFAULT_TIMEOUT = 60.0
_METHOD_RE = re.compile(r"[A-Za-z0-9][A-Za-z0-9_.-]{0,127}")
_ALLOWED_ENV = ("PATH", "HOME", "LANG", "TMPDIR")
_RUN_CALLBACK_METHODS = frozenset({"model.complete", "tool.execute"})
_WORKER_TERMINAL_STATUSES = frozenset({"timeout", "cancelled"})

StrPath = str | os.PathLike[str]
WorkerHandler = Callable[[Mapping[str, Any]], Any]
RequestHandler = Callable[[str, Mapping[str, Any]], Any]
NotificationHandler = Callable[[str, Any], Any]
EventHandler = Callable[[Mapping[str, Any]], Any]
StderrMode = Literal["capture", "discard"]


class BridgeError(RuntimeError):
    """A worker transport, protocol, or JSON-RPC error.

    ``code`` and ``data`` mirror the JSON-RPC error object when the failure
    came from a worker response.  Timeouts, crashes, and protocol failures
    carry no numeric code.
    """

    def __init__(
        self,
        message: str,
        *,
        code: int | None = None,
        data: Any = None,
        method: str | None = None,
    ) -> None:
        super().__init__(message)
        self.code = code
        self.data = data
        self.method = method


class BridgeTimeout(BridgeError):
    """A request did not receive a response within its timeout."""


class BridgeProtocolError(BridgeError):
    """The worker stream violated the framing or JSON-RPC contract."""


class WorkerExited(BridgeError):
    """The worker process exited before a pending request completed."""


@dataclass(frozen=True, slots=True)
class BridgeStatus:
    """Snapshot of bridge state.  Safe to call from any coroutine."""

    running: bool
    pid: int | None
    last_error: str | None
    restarts: int
    pending: int = 0
    closed: bool = False
    stderr_tail: str = ""


RunState = Literal["active", "cancelling", "closed"]


@dataclass(slots=True)
class _RunContext:
    handlers: Mapping[str, WorkerHandler] = field(default_factory=dict)
    on_event: EventHandler | None = None
    state: RunState = "active"
    callback_tasks: set[asyncio.Task[Any]] = field(default_factory=set)
    deadline: float | None = None


def _worker_terminal_reason(result: object) -> str | None:
    """Return the worker-reported terminal state of a settled run, if any.

    The Pi worker reports its own run timeout/cancellation as a normal
    ``agent.run`` result (``status`` = ``timeout``/``cancelled``).  The test
    fixture settles a worker-cancelled run with ``{"cancelled": true}``.
    Either shape means the worker no longer needs callbacks for that run.
    """
    if not isinstance(result, Mapping):
        return None
    status = result.get("status")
    if isinstance(status, str) and status in _WORKER_TERMINAL_STATUSES:
        return status
    if result.get("cancelled") is True:
        return "cancelled"
    return None


def _validate_method(method: object) -> str:
    if not isinstance(method, str) or not _METHOD_RE.fullmatch(method):
        raise BridgeError(f"invalid JSON-RPC method: {method!r}")
    return method


def _validate_timeout(timeout: object) -> float | None:
    if timeout is None:
        return None
    if isinstance(timeout, bool) or not isinstance(timeout, (int, float)):
        raise BridgeError(f"invalid timeout: {timeout!r}")
    value = float(timeout)
    if value <= 0:
        raise BridgeError(f"timeout must be positive: {timeout!r}")
    return value


def _validate_params(params: object) -> dict[str, Any]:
    if params is None:
        return {}
    if not isinstance(params, Mapping):
        raise BridgeError("JSON-RPC params must be an object or null")
    return {str(key): value for key, value in params.items()}


def _valid_request_id(value: object) -> bool:
    if isinstance(value, bool):
        return False
    if isinstance(value, int):
        return True
    return isinstance(value, str) and 0 < len(value) <= 256


def _worker_params(params: object) -> dict[str, Any] | None:
    if params is None:
        return {}
    if not isinstance(params, dict):
        return None
    return params


class PiBridge:
    """Supervise a single long-lived Pi worker over JSON-RPC 2.0 stdio.

    Parameters
    ----------
    worker:
        Path to the worker script.  Passed as the final argv element.
    command:
        Node executable name (default ``"node"``) or an argv prefix for
        tests (for example ``[sys.executable, "-u"]``).
    args:
        Extra arguments inserted between ``command`` and ``worker``.
    timeout:
        Default per-request timeout in seconds; ``None`` waits forever.
        ``request(..., timeout=...)`` overrides it.
    auto_restart:
        When true, a request on a crashed worker restarts it once before
        sending.  A request made before the first ``start()`` also starts
        the worker lazily.  ``restart()`` is always explicit and
        unconditional.
    stderr:
        ``"discard"`` sends worker stderr to ``DEVNULL``; ``"capture"``
        keeps a bounded tail exposed via :attr:`last_stderr`.
    on_notification:
        Optional callback ``(method, params)`` for every notification.
        Sync and async callables are accepted.
    request_handler:
        Optional fallback callback ``(method, params)`` for worker requests
        that are not routed to a ``run_agent`` handler map.
    max_line_bytes:
        Maximum accepted line size (including no newline).  Defaults to
        2 MiB and is mostly exposed for tests.
    """

    def __init__(
        self,
        worker: StrPath,
        command: str | Sequence[str] = "node",
        *,
        args: Sequence[str] = (),
        timeout: float | None = DEFAULT_TIMEOUT,
        auto_restart: bool = True,
        stderr: StderrMode = "discard",
        on_notification: NotificationHandler | None = None,
        request_handler: RequestHandler | None = None,
        max_line_bytes: int = MAX_LINE_BYTES,
        worker_env: Mapping[str, str] | None = None,
    ) -> None:
        if not str(worker):
            raise BridgeError("worker script path is required")
        if stderr not in ("capture", "discard"):
            raise BridgeError(f"stderr mode must be 'capture' or 'discard': {stderr!r}")
        if isinstance(max_line_bytes, bool) or not isinstance(max_line_bytes, int):
            raise BridgeError(f"invalid max_line_bytes: {max_line_bytes!r}")
        if max_line_bytes <= 0:
            raise BridgeError("max_line_bytes must be positive")
        if isinstance(command, str):
            argv_prefix = [command]
        else:
            argv_prefix = [str(item) for item in command]
        if not argv_prefix or not all(argv_prefix):
            raise BridgeError("worker command must not be empty")
        self._worker = Path(os.fspath(worker))
        self._argv_prefix = tuple(argv_prefix)
        self._args = tuple(str(item) for item in args)
        self._timeout = _validate_timeout(timeout)
        self._auto_restart = auto_restart
        self._stderr_mode = stderr
        self._on_notification = on_notification
        self._request_handler = request_handler
        self._max_line_bytes = max_line_bytes
        self._worker_env: dict[str, str] = {}
        for key, value in (worker_env or {}).items():
            if (
                not re.fullmatch(r"PI_WORKER_[A-Z0-9_]{1,64}", str(key))
                or not isinstance(value, str)
                or len(value) > 256
            ):
                raise BridgeError(f"invalid worker environment entry: {key!r}")
            self._worker_env[str(key)] = value

        self._process: asyncio.subprocess.Process | None = None
        self._pid: int | None = None
        self._reader_task: asyncio.Task[None] | None = None
        self._stderr_task: asyncio.Task[None] | None = None
        self._pending: dict[int | str, asyncio.Future[Any]] = {}
        self._pending_methods: dict[int | str, str] = {}
        self._next_id = itertools.count(1)
        self._runs: dict[str, _RunContext] = {}
        self._tasks: set[asyncio.Task[Any]] = set()
        self._start_lock = asyncio.Lock()
        self._write_lock = asyncio.Lock()
        self._stderr_tail = b""
        self._last_error: str | None = None
        self._restarts = 0
        self._started_once = False
        self._closed = False
        self._expected_exit = False

    # ------------------------------------------------------------------
    # Public state and convenience API
    # ------------------------------------------------------------------
    @property
    def running(self) -> bool:
        proc = self._process
        return proc is not None and proc.returncode is None

    @property
    def active_runs(self) -> int:
        """Number of live run contexts, independent of cached Worker health."""
        return len(self._runs)

    @property
    def pid(self) -> int | None:
        return self._pid if self.running else None

    @property
    def last_error(self) -> str | None:
        return self._last_error

    @property
    def restarts(self) -> int:
        return self._restarts

    @property
    def last_stderr(self) -> str:
        return self._stderr_tail.decode("utf-8", errors="replace")

    def status(self) -> BridgeStatus:
        """Return a snapshot including running state, pid, error and restarts."""
        return BridgeStatus(
            running=self.running,
            pid=self.pid,
            last_error=self._last_error,
            restarts=self._restarts,
            pending=len(self._pending),
            closed=self._closed,
            stderr_tail=self.last_stderr,
        )

    def set_notification_handler(self, handler: NotificationHandler | None) -> None:
        self._on_notification = handler

    def set_request_handler(self, handler: RequestHandler | None) -> None:
        self._request_handler = handler

    # ------------------------------------------------------------------
    # Lifecycle
    # ------------------------------------------------------------------
    async def start(self) -> None:
        """Start the worker if it is not already running.  Idempotent."""
        self._closed = False
        async with self._start_lock:
            if self.running:
                return
            await self._spawn()

    async def restart(self) -> None:
        """Stop the current worker (if any) and start a fresh one."""
        self._expected_exit = True
        self._fail_pending("worker restarting")
        await self._shutdown(graceful=True)
        # No worker is alive now, so this only cancels and drops leftover run
        # callbacks; it never sends agent.cancel to the replacement worker.
        await self._terminate_all_runs("worker restarting")
        self._closed = False
        await self._spawn()
        self._restarts += 1

    async def close(self) -> None:
        """Stop the worker and fail all pending requests.  Idempotent."""
        self._closed = True
        self._expected_exit = True
        await self._terminate_all_runs("bridge closed")
        self._fail_pending("bridge closed")
        current = asyncio.current_task()
        tasks = [task for task in self._tasks if task is not current]
        for task in tasks:
            task.cancel()
        if tasks:
            await asyncio.gather(*tasks, return_exceptions=True)
        await self._shutdown(graceful=True)

    async def _ensure_ready(self) -> None:
        if self._closed:
            raise BridgeError("bridge is closed")
        async with self._start_lock:
            if self.running:
                return
            if self._started_once and not self._auto_restart:
                raise BridgeError("worker is not running; call start() or restart()")
            was_started = self._started_once
            await self._spawn()
            if was_started:
                self._restarts += 1

    async def _spawn(self) -> None:
        if not self._worker.is_file():
            message = f"worker script not found: {self._worker}"
            self._last_error = message
            raise BridgeError(message)
        argv = [*self._argv_prefix, *self._args, os.fspath(self._worker)]
        try:
            process = await asyncio.create_subprocess_exec(
                *argv,
                stdin=asyncio.subprocess.PIPE,
                stdout=asyncio.subprocess.PIPE,
                stderr=(
                    asyncio.subprocess.PIPE
                    if self._stderr_mode == "capture"
                    else asyncio.subprocess.DEVNULL
                ),
                env=self._worker_environment(),
                limit=self._max_line_bytes + 1,
            )
        except (OSError, ValueError) as exc:
            message = f"failed to start worker {argv[0]!r}: {exc}"
            self._last_error = message
            raise BridgeError(message) from exc
        self._process = process
        self._pid = process.pid
        self._expected_exit = False
        self._started_once = True
        self._last_error = None
        self._stderr_tail = b""
        self._reader_task = asyncio.create_task(
            self._read_loop(process), name=f"pi-bridge-reader-{process.pid}"
        )
        if process.stderr is not None:
            self._stderr_task = asyncio.create_task(
                self._drain_stderr(process.stderr), name=f"pi-bridge-stderr-{process.pid}"
            )

    def _worker_environment(self) -> dict[str, str]:
        environment = {name: os.environ[name] for name in _ALLOWED_ENV if name in os.environ}
        environment.setdefault("PATH", os.defpath)
        environment.update(self._worker_env)
        return environment

    async def _shutdown(self, *, graceful: bool) -> None:
        process = self._process
        reader = self._reader_task
        stderr_task = self._stderr_task
        self._process = None
        self._pid = None
        self._reader_task = None
        self._stderr_task = None
        if process is None:
            if reader is not None and reader is not asyncio.current_task():
                reader.cancel()
                await asyncio.gather(reader, return_exceptions=True)
            if stderr_task is not None and stderr_task is not asyncio.current_task():
                stderr_task.cancel()
                await asyncio.gather(stderr_task, return_exceptions=True)
            return
        if graceful and process.stdin is not None:
            try:
                process.stdin.close()
            except (OSError, RuntimeError):
                pass
        try:
            await asyncio.wait_for(process.wait(), 2.0)
        except TimeoutError:
            try:
                process.terminate()
            except ProcessLookupError:
                pass
            try:
                await asyncio.wait_for(process.wait(), 2.0)
            except TimeoutError:
                try:
                    process.kill()
                except ProcessLookupError:
                    pass
                await process.wait()
        if reader is not None and reader is not asyncio.current_task():
            reader.cancel()
            await asyncio.gather(reader, return_exceptions=True)
        if stderr_task is not None and stderr_task is not asyncio.current_task():
            stderr_task.cancel()
            await asyncio.gather(stderr_task, return_exceptions=True)

    async def _terminate(self, process: asyncio.subprocess.Process) -> None:
        if process.returncode is not None:
            return
        try:
            process.terminate()
        except ProcessLookupError:
            return
        try:
            await asyncio.wait_for(process.wait(), 2.0)
        except TimeoutError:
            try:
                process.kill()
            except ProcessLookupError:
                pass
            await process.wait()

    # ------------------------------------------------------------------
    # Sending
    # ------------------------------------------------------------------
    async def request(
        self,
        method: str,
        params: Mapping[str, Any] | None = None,
        timeout: float | None = None,
    ) -> Any:
        """Send a JSON-RPC request and await its result.

        Raises :class:`BridgeTimeout` on timeout, :class:`WorkerExited` when
        the worker exits first, :class:`BridgeProtocolError` for stream
        violations, and :class:`BridgeError` for JSON-RPC error responses.
        The default timeout is used when ``timeout`` is ``None``.
        """
        method = _validate_method(method)
        payload_params = _validate_params(params)
        effective_timeout = self._timeout if timeout is None else _validate_timeout(timeout)
        await self._ensure_ready()
        request_id = next(self._next_id)
        future: asyncio.Future[Any] = asyncio.get_running_loop().create_future()
        self._pending[request_id] = future
        self._pending_methods[request_id] = method
        try:
            await self._send(
                {
                    "jsonrpc": "2.0",
                    "id": request_id,
                    "method": method,
                    "params": payload_params,
                }
            )
        except BaseException:
            self._pending.pop(request_id, None)
            self._pending_methods.pop(request_id, None)
            future.cancel()
            raise
        try:
            if effective_timeout is None:
                return await future
            return await asyncio.wait_for(future, effective_timeout)
        except TimeoutError as exc:
            self._pending.pop(request_id, None)
            future.cancel()
            raise BridgeTimeout(
                f"request {method!r} timed out after {effective_timeout:g}s",
                method=method,
            ) from exc
        except asyncio.CancelledError:
            self._pending.pop(request_id, None)
            future.cancel()
            raise
        finally:
            self._pending_methods.pop(request_id, None)

    async def notify(self, method: str, params: Mapping[str, Any] | None = None) -> None:
        """Send a JSON-RPC notification (no id, no response expected)."""
        method = _validate_method(method)
        payload_params = _validate_params(params)
        await self._ensure_ready()
        await self._send({"jsonrpc": "2.0", "method": method, "params": payload_params})

    async def initialize(
        self, params: Mapping[str, Any] | None = None, timeout: float | None = None
    ) -> Any:
        return await self.request("worker.initialize", params, timeout=timeout)

    async def health(self, timeout: float | None = None) -> Any:
        return await self.request("worker.health", {}, timeout=timeout)

    async def health_existing(
        self,
        expected_pid: int,
        expected_generation: int,
        timeout: float | None = None,
    ) -> Any:
        """Probe only the exact live Worker; never spawn a replacement.

        This is deliberately separate from :meth:`health`: the latter goes
        through ``_ensure_ready`` and may restart a crashed Worker.  Health
        refresh after an ordinary run must never have that side effect.
        """
        if expected_pid is None or self._closed:
            raise WorkerExited("worker is not available")
        effective_timeout = self._timeout if timeout is None else _validate_timeout(timeout)
        self._check_identity(expected_pid, expected_generation)
        request_id = next(self._next_id)
        future: asyncio.Future[Any] = asyncio.get_running_loop().create_future()
        self._pending[request_id] = future
        self._pending_methods[request_id] = "worker.health"
        try:
            await self._send(
                {
                    "jsonrpc": "2.0",
                    "id": request_id,
                    "method": "worker.health",
                    "params": {},
                },
                expected_pid=expected_pid,
                expected_generation=expected_generation,
            )
            result = await asyncio.wait_for(future, effective_timeout)
        except TimeoutError as exc:
            self._pending.pop(request_id, None)
            self._pending_methods.pop(request_id, None)
            if not future.done():
                future.cancel()
            raise BridgeTimeout("worker.health timed out") from exc
        except BaseException:
            self._pending.pop(request_id, None)
            self._pending_methods.pop(request_id, None)
            if not future.done():
                future.cancel()
            raise
        finally:
            self._pending.pop(request_id, None)
            self._pending_methods.pop(request_id, None)
        self._check_identity(expected_pid, expected_generation)
        return result

    def _check_identity(self, expected_pid: int, expected_generation: int) -> None:
        process = self._process
        if (
            process is None
            or process.returncode is not None
            or process.pid != expected_pid
            or self._restarts != expected_generation
        ):
            raise WorkerExited("worker process/generation changed")

    async def _send(
        self,
        payload: Mapping[str, Any],
        *,
        expected_pid: int | None = None,
        expected_generation: int | None = None,
    ) -> None:
        try:
            line = json.dumps(payload, ensure_ascii=False, separators=(",", ":")) + "\n"
        except (TypeError, ValueError, RecursionError) as exc:
            raise BridgeError(f"message is not JSON serializable: {exc}") from exc
        data = line.encode("utf-8")
        if len(data) > self._max_line_bytes + 1:
            raise BridgeError(f"outgoing message exceeds {self._max_line_bytes} bytes")
        async with self._write_lock:
            process = self._process
            if process is None or process.stdin is None or process.returncode is not None:
                raise BridgeError("worker is not running")
            if expected_pid is not None and (
                process.pid != expected_pid
                or expected_generation is None
                or self._restarts != expected_generation
            ):
                raise WorkerExited("worker process/generation changed before send")
            try:
                process.stdin.write(data)
                await process.stdin.drain()
            except (BrokenPipeError, ConnectionResetError, RuntimeError, OSError) as exc:
                raise BridgeError(f"failed to write to worker: {exc}") from exc

    # ------------------------------------------------------------------
    # Receiving
    # ------------------------------------------------------------------
    async def _drain_stderr(self, stream: asyncio.StreamReader) -> None:
        while True:
            try:
                chunk = await stream.read(4096)
            except (ConnectionResetError, ValueError):
                return
            if not chunk:
                return
            self._stderr_tail = (self._stderr_tail + chunk)[-MAX_STDERR_BYTES:]

    async def _read_loop(self, process: asyncio.subprocess.Process) -> None:
        stream = process.stdout
        assert stream is not None
        try:
            while True:
                try:
                    raw = await stream.readline()
                except ValueError:
                    await self._protocol_failure(
                        f"worker line exceeds {self._max_line_bytes} bytes"
                    )
                    return
                except (ConnectionResetError, BrokenPipeError):
                    return
                if not raw:
                    return
                if not await self._dispatch_line(raw):
                    return
        except asyncio.CancelledError:
            raise
        except Exception as exc:  # pragma: no cover - defensive
            self._last_error = f"reader failed: {type(exc).__name__}: {exc}"
            self._fail_pending(self._last_error, exc_type=BridgeError)
        finally:
            if self._process is process:
                self._process = None
                self._pid = None
                if process.returncode is None:
                    try:
                        await asyncio.wait_for(process.wait(), 1.0)
                    except TimeoutError:
                        try:
                            process.terminate()
                        except ProcessLookupError:
                            pass
                        try:
                            await asyncio.wait_for(process.wait(), 1.0)
                        except TimeoutError:
                            try:
                                process.kill()
                            except ProcessLookupError:
                                pass
                            await process.wait()
                if not self._expected_exit:
                    code = process.returncode
                    message = f"worker exited unexpectedly (code {code})"
                    self._last_error = message
                    await self._terminate_all_runs(message)
                    self._fail_pending(message, exc_type=WorkerExited)

    async def _dispatch_line(self, raw: bytes) -> bool:
        line = raw.rstrip(b"\r\n")
        if len(line) > self._max_line_bytes:
            await self._protocol_failure(f"worker line exceeds {self._max_line_bytes} bytes")
            return False
        try:
            text = line.decode("utf-8")
        except UnicodeDecodeError:
            await self._protocol_failure("worker sent invalid UTF-8")
            return False
        try:
            message = json.loads(text)
        except json.JSONDecodeError as exc:
            await self._protocol_failure(f"worker sent malformed JSON: {exc.msg}")
            return False
        except RecursionError:
            await self._protocol_failure("worker JSON is nested too deeply")
            return False
        if not isinstance(message, dict):
            await self._protocol_failure("worker message is not a JSON object")
            return False
        if message.get("jsonrpc") != "2.0":
            await self._protocol_failure("worker message is missing jsonrpc '2.0'")
            return False

        has_method = "method" in message
        has_id = "id" in message
        has_result = "result" in message
        has_error = "error" in message

        if has_method:
            if has_result or has_error:
                await self._protocol_failure(
                    "worker message mixes request/notification with a response"
                )
                return False
            try:
                method = _validate_method(message["method"])
            except BridgeError as exc:
                await self._protocol_failure(str(exc))
                return False
            if has_id and not _valid_request_id(message["id"]):
                await self._protocol_failure("worker request id is invalid")
                return False
            if has_id:
                self._track(
                    self._handle_worker_request(message["id"], method, message.get("params"))
                )
            else:
                self._dispatch_notification(method, message.get("params"))
            return True

        if not has_id:
            await self._protocol_failure("worker response has no id")
            return False
        if not _valid_request_id(message["id"]):
            await self._protocol_failure("worker response id is invalid")
            return False
        if has_result == has_error:
            await self._protocol_failure("worker response must have exactly one of result/error")
            return False
        request_id = message["id"]
        future = self._pending.pop(request_id, None)
        if future is None or future.done():
            # A late response after a timeout or cancellation is harmless.
            return True
        if has_error:
            error = message["error"]
            if (
                not isinstance(error, dict)
                or isinstance(error.get("code"), bool)
                or not isinstance(error.get("code"), int)
                or not isinstance(error.get("message"), str)
            ):
                await self._protocol_failure("worker response error object is invalid")
                return False
            future.set_exception(
                BridgeError(
                    error["message"],
                    code=error["code"],
                    data=error.get("data"),
                    method=self._pending_methods.get(request_id),
                )
            )
        else:
            future.set_result(message["result"])
        return True

    def _dispatch_notification(self, method: str, params: Any) -> None:
        if self._on_notification is not None:
            self._track(self._invoke_notification(self._on_notification, method, params))
        if method != "agent.event" or not isinstance(params, Mapping):
            return
        run_id = params.get("run_id")
        if not isinstance(run_id, str):
            return
        context = self._runs.get(run_id)
        if context is not None and context.on_event is not None:
            self._track(self._invoke_event(context.on_event, params))

    async def _invoke_notification(
        self, handler: NotificationHandler, method: str, params: Any
    ) -> None:
        try:
            result = handler(method, params)
            if inspect.isawaitable(result):
                await result
        except asyncio.CancelledError:
            raise
        except Exception as exc:
            self._last_error = f"notification handler failed: {type(exc).__name__}: {exc}"

    async def _invoke_event(self, handler: EventHandler, params: Mapping[str, Any]) -> None:
        try:
            result = handler(params)
            if inspect.isawaitable(result):
                await result
        except asyncio.CancelledError:
            raise
        except Exception as exc:
            self._last_error = f"event handler failed: {type(exc).__name__}: {exc}"

    async def _handle_worker_request(
        self, request_id: int | str, method: str, raw_params: Any
    ) -> None:
        params = _worker_params(raw_params)
        if params is None:
            await self._reply_error(request_id, -32602, "params must be an object")
            return
        run_id = params.get("run_id")
        context = self._runs.get(run_id) if isinstance(run_id, str) else None
        is_callback = method in _RUN_CALLBACK_METHODS
        if is_callback:
            rejection = self._callback_rejection(method, run_id, context)
            if rejection is not None:
                await self._reply_error(request_id, -32602, rejection)
                return
        handler = self._resolve_handler(method, params)
        if handler is None:
            await self._reply_error(request_id, -32601, f"method not found: {method}")
            return
        task = asyncio.current_task() if is_callback else None
        tracked = context if task is not None else None
        if tracked is not None:
            tracked.callback_tasks.add(task)
        try:
            result = handler(method, params)
            if inspect.isawaitable(result):
                result = await result
        except asyncio.CancelledError:
            raise
        except Exception as exc:
            await self._reply_error(
                request_id,
                -32603,
                f"handler failed for {method!r}: {type(exc).__name__}: {exc}",
            )
            return
        finally:
            if tracked is not None and task is not None:
                tracked.callback_tasks.discard(task)
        await self._reply_result(request_id, result)

    def _callback_rejection(
        self,
        method: str,
        run_id: object,
        context: _RunContext | None,
    ) -> str | None:
        """Why a run-scoped callback request must not execute, or ``None``."""
        if not isinstance(run_id, str) or not run_id:
            return f"{method} requires a run_id"
        if context is None or context.state != "active":
            return f"run is not active: {run_id!r}"
        deadline = context.deadline
        if deadline is not None and asyncio.get_running_loop().time() >= deadline:
            return f"run deadline exceeded: {run_id!r}"
        return None

    def _resolve_handler(
        self, method: str, params: Mapping[str, Any]
    ) -> Callable[[str, Mapping[str, Any]], Any] | None:
        run_id = params.get("run_id")
        if isinstance(run_id, str):
            context = self._runs.get(run_id)
            if context is not None:
                handler = context.handlers.get(method)
                if handler is not None:
                    return lambda _method, values: handler(values)
        return self._request_handler

    async def _reply_result(self, request_id: int | str, result: Any) -> None:
        try:
            await self._send({"jsonrpc": "2.0", "id": request_id, "result": result})
        except BridgeError as exc:
            self._last_error = f"failed to answer worker request: {exc}"
            await self._reply_error(
                request_id,
                -32603,
                f"handler result could not be serialized: {exc}",
            )
        except asyncio.CancelledError:
            raise

    async def _reply_error(self, request_id: int | str, code: int, message: str) -> None:
        try:
            await self._send(
                {
                    "jsonrpc": "2.0",
                    "id": request_id,
                    "error": {"code": code, "message": message},
                }
            )
        except BridgeError as exc:
            self._last_error = f"failed to answer worker request: {exc}"
        except asyncio.CancelledError:
            raise

    async def _protocol_failure(self, message: str) -> None:
        self._last_error = message
        self._expected_exit = True
        await self._terminate_all_runs(message)
        self._fail_pending(message, exc_type=BridgeProtocolError)
        process = self._process
        if process is not None:
            await self._terminate(process)

    def _fail_pending(self, message: str, *, exc_type: type[BridgeError] = BridgeError) -> None:
        pending = self._pending
        methods = self._pending_methods
        self._pending = {}
        self._pending_methods = {}
        for request_id, future in pending.items():
            if future.done():
                continue
            future.set_exception(exc_type(message, method=methods.get(request_id)))

    # ------------------------------------------------------------------
    # Agent convenience
    # ------------------------------------------------------------------
    async def run_agent(
        self,
        params: Mapping[str, Any],
        handlers: Mapping[str, WorkerHandler] | None = None,
        timeout: float | None = None,
        *,
        on_event: EventHandler | None = None,
    ) -> Any:
        """Run one worker ``agent.run`` turn and route its requests/events.

        ``handlers`` maps worker request methods (``model.complete``,
        ``tool.execute``) to callables that receive the params mapping.  A
        handler sees the ``run_id`` the bridge assigned.  ``on_event`` is
        called for each ``agent.event`` notification carrying that run id.
        Cancelling the returned coroutine, a request timeout, a worker error or
        crash, and a worker-reported timeout/cancel all terminate the run:
        ``agent.cancel`` is sent best-effort, in-flight model/tool handler
        tasks are cancelled, and the run context is closed.  No retry is
        attempted and an already rejected run never executes a handler.
        """
        run_params = _validate_params(params)
        run_id_value = run_params.get("run_id")
        if run_id_value is None:
            run_id = f"run-{next(self._next_id)}"
        elif isinstance(run_id_value, str) and run_id_value:
            run_id = run_id_value
        else:
            raise BridgeError("run_id must be a non-empty string when provided")
        run_params["run_id"] = run_id
        if run_id in self._runs:
            raise BridgeError(f"run_id is already active: {run_id!r}")
        if handlers is not None and not isinstance(handlers, Mapping):
            raise BridgeError("handlers must be a mapping of method to callable")
        for method, handler in (handlers or {}).items():
            _validate_method(method)
            if not callable(handler):
                raise BridgeError(f"handler for {method!r} is not callable")
        effective_timeout = self._timeout if timeout is None else _validate_timeout(timeout)
        loop = asyncio.get_running_loop()
        self._runs[run_id] = _RunContext(
            handlers=dict(handlers or {}),
            on_event=on_event,
            deadline=None if effective_timeout is None else loop.time() + effective_timeout,
        )
        try:
            result = await self.request("agent.run", run_params, timeout=timeout)
        except asyncio.CancelledError:
            await self._terminate_run(run_id, "cancelled")
            raise
        except BridgeTimeout:
            await self._terminate_run(run_id, "timeout")
            raise
        except BridgeError:
            await self._terminate_run(run_id, "worker failure")
            raise
        else:
            settled = _worker_terminal_reason(result)
            if settled is not None:
                # The worker already gave up on this run; make sure no local
                # model/tool callback keeps running for it.
                await self._terminate_run(run_id, settled)
            return result
        finally:
            self._runs.pop(run_id, None)

    async def _terminate_run(self, run_id: str, reason: str) -> None:
        """Close one run: reject callbacks, notify the worker, cancel handlers.

        ``reason`` describes the trigger for callers/readers; it does not
        change the wire payload of ``agent.cancel``.  Safe to call more than
        once and from a callback task of another run.
        """
        context = self._runs.get(run_id)
        if context is None or context.state == "closed":
            return
        if context.state == "active":
            context.state = "cancelling"
            if self.running:
                # Fire-and-forget: a dead or slow worker must never block
                # termination, and the notification is best-effort only.
                self._track(self._cancel_notification(run_id))
        current = asyncio.current_task()
        pending = [
            task for task in context.callback_tasks if task is not current and not task.done()
        ]
        for task in pending:
            task.cancel()
        if pending:
            await asyncio.gather(*pending, return_exceptions=True)
        context.callback_tasks.clear()
        context.state = "closed"
        self._runs.pop(run_id, None)

    async def _terminate_all_runs(self, reason: str) -> None:
        for run_id in list(self._runs):
            await self._terminate_run(run_id, reason)

    async def _cancel_notification(self, run_id: str) -> None:
        try:
            await self.notify("agent.cancel", {"run_id": run_id})
        except asyncio.CancelledError:
            raise
        except BridgeError:
            # The worker may already be gone; cancellation is best-effort.
            return

    # ------------------------------------------------------------------
    # Background task bookkeeping
    # ------------------------------------------------------------------
    def _track(self, coroutine: Awaitable[Any]) -> None:
        task = asyncio.create_task(coroutine)
        self._tasks.add(task)
        task.add_done_callback(self._task_finished)

    def _task_finished(self, task: asyncio.Task[Any]) -> None:
        self._tasks.discard(task)
        if task.cancelled():
            return
        exception = task.exception()
        if exception is not None:
            self._last_error = f"background task failed: {type(exception).__name__}: {exception}"
