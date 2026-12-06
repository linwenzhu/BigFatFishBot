# Pi runtime worker (`runtimes/pi`)

Line-delimited JSON-RPC 2.0 worker that runs the **real**
`@earendil-works/pi-agent-core` agent loop while a Python host owns every model
call and every tool execution.

This directory is an integration component only. It does not replace or modify
the Python application, and it has no production deployment story of its own.

## Design

```
Python host                                   Node worker
-----------                                   -----------
agent.run          ───────────────────────▶   Pi Agent
                                             │  real agent loop
                   ◀───────────────────────   model.complete
Python model adapter                          │  streamFn bridge
                   ────────────────────────▶   completion
                                             │
                   ◀───────────────────────   tool.execute
Python tool executor                          │  AgentTool.execute
                   ────────────────────────▶   tool result
                   ◀───────────────────────   agent.event (summaries)
final agent.run result ◀─────────────────────
```

- The worker never reads API keys, never imports a provider transport for a
  request, and never performs network I/O on startup or during a run.
- `model.complete` is a single completion contract, not token streaming. The
  worker converts the completion into an `AssistantMessageEventStream` using
  `createAssistantMessageEventStream` from `@earendil-works/pi-ai`.
- Pi validates tool arguments, handles unknown tools, builds tool-result
  messages, and drives continuation. There is no second, hand-written agent
  loop.

## Version pin and runtime

| Item | Value |
| --- | --- |
| `node` | `>=22.19.0` (Pi requirement) |
| `@earendil-works/pi-agent-core` | `1.8.0` exactly |
| `@earendil-works/pi-ai` | `1.8.0` exactly |
| TypeScript execution | Node type stripping, no build step |
| Tested with | Node `26.12.1`, npm `11.20.0` |

The entry point is `src/main.ts`. The worker exits at startup if the installed
Pi versions do not match `1.8.0`.

```bash
cd runtimes/pi
npm install --ignore-scripts
npm test
npm start          # node src/main.ts, speaks JSON-RPC on stdin/stdout
```

`npm run typecheck` runs `tsc --noEmit`; the TypeScript is erasable and runs
directly under Node's type stripping. Build output, if ever added, belongs in
`dist/` and is ignored.

## Environment variables

| Variable | Default | Meaning |
| --- | --- | --- |
| `PI_WORKER_LOG_LEVEL` | `info` | `silent`, `error`, `warn`, `info`, or `debug`. Logs go to **stderr** only. |
| `PI_WORKER_MAX_ACTIVE_RUNS` | `16` | Concurrent `agent.run` cap, clamped to `1..256`. |

No provider key environment variable is read. The test harness explicitly
removes `*_API_KEY`, `OPENAI_API_KEY`, `ANTHROPIC_API_KEY`, `GOOGLE_API_KEY`, and
`GEMINI_API_KEY` before spawning the worker.

## Transport

- One UTF-8 JSON object per line (`\n` terminated) on stdin/stdout. No batch
  arrays, no headers.
- **stdout carries JSON-RPC only.** Diagnostics go to stderr and never include
  message text, tool arguments, tool output, or credentials.
- Python requests use any string or numeric `id`. Worker requests use ids of
  the form `"w-1"`, `"w-2"`, ... so the two id spaces cannot collide.
- A response to an unknown or already-aborted worker request is ignored.
- `agent.cancel` is accepted both as a request and as a fire-and-forget
  notification. The Python bridge sends it as a notification when its
  `run_agent()` task is cancelled, so the notification form is supported.
- `worker.shutdown` returns its result and then the process exits after aborting
  active runs.

## Python → worker methods

### `worker.initialize`

Optional and idempotent. Request:

```json
{"jsonrpc":"2.0","id":1,"method":"worker.initialize","params":{"protocol_version":"1.0"}}
```

Result:

```json
{
  "name": "bigfatfish-pi-worker",
  "version": "0.1.0",
  "protocol_version": "1.0",
  "pi_agent_core_version": "1.8.0",
  "pi_ai_version": "1.8.0",
  "required_pi_version": "1.8.0",
  "versions_match_pin": true,
  "capabilities": {
    "concurrent_runs": true,
    "cancel": true,
    "model_rpc": "model.complete",
    "tool_rpc": "tool.execute",
    "event_notifications": "agent.event"
  }
}
```

### `worker.health`

```json
{"jsonrpc":"2.0","id":2,"method":"worker.health","params":{}}
```

Result includes `status`, `initialized`, `shutting_down`, `uptime_ms`,
`active_runs`, `max_active_runs`, `pi_agent_core_version`, and
`pi_ai_version`.

### `agent.run`

Request params:

```json
{
  "run_id": "0b6f2a5e-...",
  "messages": [
    {"role": "system", "content": "You are a helpful assistant."},
    {"role": "user", "content": "hello"}
  ],
  "tools": [
    {
      "name": "echo",
      "label": "Echo",
      "description": "Echo a value",
      "parameters": {
        "type": "object",
        "properties": {"value": {"type": "string"}},
        "required": ["value"]
      }
    }
  ],
  "limits": {"max_model_calls": 8, "max_tool_calls": 8, "timeout_ms": 120000},
  "max_tokens": 1024
}
```

Result:

```json
{
  "run_id": "0b6f2a5e-...",
  "status": "completed",
  "stop_reason": "stop",
  "model_calls": 1,
  "tool_calls": 0,
  "elapsed_ms": 123
}
```

`error` is added for non-completed runs (and for a failed completed turn).

`status` values:

| Status | Meaning |
| --- | --- |
| `completed` | The Pi loop ended without a model/worker error. `stop_reason` may be `stop`, `length`, or `toolUse`. |
| `cancelled` | `agent.cancel` was called during the run. |
| `timeout` | The run exceeded `limits.timeout_ms`. |
| `failed` | A model error, worker limit, internal failure, or an aborted/error assistant turn. |

`stop_reason` is the final `AssistantMessage.stopReason` (`stop`, `length`,
`toolUse`, `error`, `aborted`) or `null` if no assistant message was produced.

#### Messages

The array is Pi-compatible:

```json
{"role":"system","content":"..."}
{"role":"user","content":"..."}
{"role":"user","content":[{"type":"text","text":"..."},{"type":"image","data":"...","mimeType":"image/png"}]}
{"role":"assistant","content":[{"type":"text","text":"..."},{"type":"toolCall","id":"call-1","name":"echo","arguments":{"value":"abc"}}]}
{"role":"toolResult","toolCallId":"call-1","toolName":"echo","content":[{"type":"text","text":"abc"}],"isError":false}
```

Rules enforced by the worker:

- A leading system message is lifted into `AgentInitialState.systemPrompt`, so Pi
  can attach the tool declarations to the leading system message. Later system
  messages are passed through.
- The final message must be `user` or `toolResult`; this is required by
  `Agent.continue()`. The worker returns `-32602` for a final `assistant` or
  `system` message.
- At least one non-system message is required.
- Incoming assistant `arguments` may be an object or a JSON-object string.
- `toolResult.content` may be a string or an array of text/image parts.
- Up to 2000 messages and 128 tools; duplicate tool names are rejected.

#### Tools

Each declaration becomes a real Pi `AgentTool`. Pi performs JSON Schema
validation and unknown-tool handling before `execute` runs. A malformed
declaration rejects the whole request with `-32602`; a malformed tool call
becomes an error tool result, not arbitrary execution.

#### Limits

| Field | Default | Allowed |
| --- | --- | --- |
| `max_model_calls` | `16` | `1..1000` |
| `max_tool_calls` | `32` | `0..10000` |
| `timeout_ms` | `120000` | `1..3600000` |
| `max_tokens` | `4096` | `1..1000000` |

- `model_calls` counts `model.complete` RPCs actually dispatched. Exceeding the
  cap terminates the run with a Pi error assistant message and `status:"failed"`.
- `tool_calls` counts `tool.execute` RPCs actually dispatched. Unknown tools and
  calls denied by the cap are not counted. Exceeding the cap aborts the run and
  reports `status:"failed"`.
- `timeout_ms` covers the whole run. Timeout aborts pending model and tool RPCs.
- `agent.cancel` aborts the agent; the run settles as `cancelled`.
- Aborted pending RPCs are removed from the worker's table. A late Python
  response is ignored. A pending provider request on the Python side is not
  cancellable by this protocol; Python must apply its own provider timeout.

### `agent.cancel`

```json
{"jsonrpc":"2.0","id":3,"method":"agent.cancel","params":{"run_id":"0b6f2a5e-..."}}
```

Result: `{"run_id":"...","cancelled":true,"status":"cancelling"}`. The final
`agent.run` response settles as `cancelled`. Unknown `run_id` returns
`-32002`.

Cancellation also works as a notification, which is what the Python bridge
sends when its `run_agent()` coroutine is cancelled:

```json
{"jsonrpc":"2.0","method":"agent.cancel","params":{"run_id":"0b6f2a5e-..."}}
```

A notification has no response, so an unknown `run_id` is only logged at debug
level and has no effect.

### `worker.shutdown`

```json
{"jsonrpc":"2.0","id":4,"method":"worker.shutdown","params":{}}
```

Result: `{"status":"shutting_down","aborted_runs":0}`. Active runs are aborted;
their `agent.run` responses may or may not be observed before exit. Further
requests receive `-32004`.

## Worker → Python requests

### `model.complete`

Request:

```json
{
  "jsonrpc": "2.0",
  "id": "w-1",
  "method": "model.complete",
  "params": {
    "run_id": "0b6f2a5e-...",
    "call_id": "0b6f2a5e-...:model:1",
    "call_index": 1,
    "model": "python-rpc",
    "messages": [
      {"role": "system", "content": "You are a helpful assistant."},
      {"role": "user", "content": "hello"}
    ],
    "tools": [
      {"name":"echo","label":"Echo","description":"Echo a value","parameters":{"type":"object"}}
    ],
    "max_tokens": 1024
  }
}
```

`model` is a routing hint only. The worker has no provider configuration;
Python chooses the actual provider/model and should return it in `model`.

Result (a single completion):

```json
{
  "text": "hello",
  "tool_calls": [
    {"id": "call-1", "name": "echo", "arguments": {"value": "abc"}}
  ],
  "usage": {"input": 11, "output": 7},
  "model": "the-actual-model-id",
  "finish_reason": "tool_calls"
}
```

`tool_calls[].arguments` may be an object or a JSON-object string. `usage` may
also use `input_tokens`/`output_tokens` and optional cache fields.

Errors may be returned as an application-level result:

```json
{"error": {"message": "provider exploded"}}
```

or as a JSON-RPC error response. Both become a Pi `error` stream; the worker
does not throw out of `streamFn`.

`finish_reason` mapping:

| Python finish_reason | Pi stopReason |
| --- | --- |
| `stop` | `stop` (or `toolUse` if tool calls exist) |
| `tool_calls`, `tool_use`, `function_call` | `toolUse` if tool calls exist |
| `length` | `length` |
| `error` | `error` |
| `aborted`, `cancelled`, `canceled` | `aborted` |
| `content_filter`, `safety` | `error` |

The worker emits a valid Pi stream: `start`, then `text_start`/`text_delta`/
`text_end`, `toolcall_start`/`toolcall_delta`/`toolcall_end`, then `done`; error
paths emit `start` then `error`. The completion is delivered as one text delta,
because `model.complete` is not token-streaming.

### `tool.execute`

Request:

```json
{
  "jsonrpc": "2.0",
  "id": "w-2",
  "method": "tool.execute",
  "params": {
    "run_id": "0b6f2a5e-...",
    "tool_call_id": "call-1",
    "name": "echo",
    "arguments": {"value": "abc"}
  }
}
```

Result:

```json
{"content": "abc", "details": {"length": 3}, "is_error": false}
```

`content` must be a string. `details` is optional JSON. `is_error` (or camelCase
`isError`) maps to `AgentToolResult.isError`. The worker returns a Pi
`AgentToolResult` with `content:[{type:"text",text}]`. A malformed result, an
RPC error, an abort, or a missing handler becomes an error tool result; it never
crashes the agent loop.

### `agent.event`

Notification, no id:

```json
{
  "jsonrpc": "2.0",
  "method": "agent.event",
  "params": {
    "run_id": "0b6f2a5e-...",
    "seq": 7,
    "type": "tool_execution_end",
    "tool_call_id": "call-1",
    "tool_name": "echo",
    "is_error": false,
    "duration_ms": 4
  }
}
```

`seq` starts at 1 for each run. Summaries only; they never contain message text,
deltas, tool arguments, tool results, or full messages.

Summary fields are emitted in snake_case and duplicated in camelCase for host
compatibility (`tool_name`/`toolName`, `tool_call_id`/`toolCallId`,
`is_error`/`isError`, and so on). The Python bridge reads the camelCase aliases.

| `type` | Additional fields |
| --- | --- |
| `agent_start` | — |
| `agent_end` | `message_count` / `messageCount` |
| `turn_start` | — |
| `turn_end` | `role`, `stop_reason` / `stopReason`, `tool_result_count` / `toolResultCount`, `content_types` / `contentTypes` |
| `message_start` | `role`, `content_types` / `contentTypes`, `text_length` / `textLength`, `tool_call_count` / `toolCallCount` |
| `message_update` | `role`, `event_type` / `eventType` (for example `text_delta`) |
| `message_end` | `role`, `content_types` / `contentTypes`, `text_length` / `textLength`, `tool_call_count` / `toolCallCount`, `stop_reason` / `stopReason`, `has_error` / `hasError`, `is_error` / `isError` |
| `tool_execution_start` | `tool_call_id` / `toolCallId`, `tool_name` / `toolName` |
| `tool_execution_update` | `tool_call_id` / `toolCallId`, `tool_name` / `toolName` |
| `tool_execution_end` | `tool_call_id` / `toolCallId`, `tool_name` / `toolName`, `is_error` / `isError`, `duration_ms` / `durationMs` |

## JSON-RPC error codes

| Code | Meaning |
| --- | --- |
| `-32700` | Parse error |
| `-32600` | Invalid request |
| `-32601` | Method not found |
| `-32602` | Invalid params |
| `-32603` | Internal error |
| `-32001` | Duplicate active `run_id` |
| `-32002` | Unknown active `run_id` |
| `-32003` | Too many concurrent runs |
| `-32004` | Worker is shutting down |
| `-32005` | JSON-RPC peer closed (local outbound request) |

## Tests

```bash
cd runtimes/pi
npm test
```

The suite uses `node:test` and spawns the real worker with a fake Python host.
No network, provider key, or paid model call is used. It covers:

- protocol initialization/health/shutdown, unknown methods, invalid params, and
  duplicate run ids;
- single text completion, one tool call, two sequential tool calls, tool-result
  roundtrip, initial `toolResult` history through `Agent.continue()`;
- unknown tool, malformed tool response, application-level model error, JSON-RPC
  model error, malformed completion, and `length` mapping;
- timeout during model and tool execution, `agent.cancel` as a request and as a
  notification, `max_model_calls`, `max_tool_calls`, and `max_tool_calls=0`;
- two concurrent runs with interleaved model/tool RPCs and independent event
  sequences;
- event-payload redaction and stdout JSON-only checks.

Last run on Node 26.12.1: **20 tests, 20 pass, 0 fail** (~3.0 s).

The Python-side integration tests in `tests/test_pi_runtime.py` also run this
worker with a fake model and tool: 4 passed. No provider/network call is made.

## TypeScript

`tsconfig.json` uses `module`/`moduleResolution` `NodeNext`, `strict`,
`verbatimModuleSyntax`, `allowImportingTsExtensions`, and `erasableSyntaxOnly`.
There is no emit step and no runtime dependency on TypeScript. `npm run
typecheck` passes.

## Limitations

- **No token streaming.** A model call yields one completion; Python must
  aggregate provider streaming itself.
- **Python owns cancellation of provider work.** The worker aborts its wait and
  ignores late responses, but cannot tell Python to cancel an in-flight provider
  request (there is no extra notification method).
- **Sequential tool execution** (`toolExecution: "sequential"`). Pi supports
  parallel tool calls, but sequential mode keeps the stdio contract deterministic
  and the limits easy to reason about.
- **One stdio connection.** No reconnect, authentication, persistence, or
  multi-tenant isolation. Run one worker per trusted Python host/process.
- **Tool side effects are not reversible.** Timeout/cancel only stops waiting;
  Python may still complete a tool operation.
- **Unknown/denied tool calls are not counted** in `tool_calls`; only dispatched
  `tool.execute` RPCs are.
- **No production deployment configuration.** Secrets, process supervision,
  packaging, and deployment belong to the Python host.
- **System prompt is single-wire-string.** Pi system sections are flattened when
  sending to Python.

## Pi 1.8.0 integration notes

- `new Agent({ initialState: { messages, systemPrompt, tools, model }, streamFn,
  toolExecution: "sequential" })` creates the real loop.
- `agent.continue()` works with initial messages when the final message is a
  `user` or `toolResult` message. It throws for a final `assistant` message or an
  all-system transcript; the worker validates both before starting.
- `createAssistantMessageEventStream()` plus `start`/`done`/`error` events is the
  supported extension point for a custom `streamFn`. The final `done` message is
  what Pi appends to the transcript, so it must carry the full content.
- Pi handles unknown tools (`Tool <name> not found`), schema validation, and
  tool-result messages itself; the bridge only supplies the RPC execution.
- No Pi API blockers were found for this integration.
