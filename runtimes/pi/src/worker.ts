import { Agent } from "@earendil-works/pi-agent-core";
import type { AgentEvent, AgentTool, StreamFn } from "@earendil-works/pi-agent-core";
import type { AssistantMessage, AssistantMessageEventStream, Message, SimpleStreamOptions, TranscriptContext } from "@earendil-works/pi-ai";
import type { AssistantMessageEvent } from "@earendil-works/pi-ai";
import { createAssistantMessageEventStream } from "@earendil-works/pi-ai";
import { RPC_ERROR, RpcError, errorMessage, isAbortError } from "./errors.ts";
import { log } from "./log.ts";
import type { NormalizedTool } from "./messages.ts";
import { normalizeRunMessages, parseTools, toWireMessages, toWireTools } from "./messages.ts";
import {
  abortMessage,
  createAssistantMessage,
  createModelDescriptor,
  emitCompletionStream,
  emitErrorStream,
  modelFailureMessage,
} from "./model-stream.ts";
import type { JsonRpcPeer } from "./rpc.ts";
import { createAgentTools } from "./tools.ts";
import type { ToolRunContext } from "./tools.ts";
import { PI_AGENT_CORE_VERSION, PI_AI_VERSION, PROTOCOL_VERSION, REQUIRED_PI_VERSION, WORKER_VERSION } from "./versions.ts";

interface RunLimits {
  maxModelCalls: number;
  maxToolCalls: number;
  timeoutMs: number;
}

interface RunState {
  runId: string;
  modelId: string;
  wireTools: NormalizedTool[];
  declaredTools: Map<string, NormalizedTool>;
  limits: RunLimits;
  counters: { modelCalls: number; toolCalls: number };
  maxTokens: number;
  startedAt: number;
  seq: number;
  agent?: Agent;
  timer?: NodeJS.Timeout;
  initialMessageCount: number;
  cancelled: boolean;
  timedOut: boolean;
  abortRequested: boolean;
  limitError?: string;
  internalError?: string;
  finished: boolean;
}

interface ParsedRun {
  runId: string;
  messages: unknown;
  tools: NormalizedTool[];
  limits: RunLimits;
  maxTokens: number;
}

export type RunStatus = "completed" | "cancelled" | "timeout" | "failed";

export interface RunResult {
  run_id: string;
  status: RunStatus;
  stop_reason: string | null;
  model_calls: number;
  tool_calls: number;
  elapsed_ms: number;
  error?: string;
}

export interface PiWorkerOptions {
  maxActiveRuns?: number;
}

function isRecord(value: unknown): value is Record<string, unknown> {
  return typeof value === "object" && value !== null && !Array.isArray(value);
}

function invalid(message: string): never {
  throw new RpcError(RPC_ERROR.invalidParams, message);
}

function parseRunId(value: unknown): string {
  if (typeof value !== "string" || value.length === 0 || value.length > 128) {
    invalid("run_id must be a non-empty string of at most 128 characters");
  }
  if (/[\u0000-\u001f\u007f]/.test(value)) invalid("run_id must not contain control characters");
  return value;
}

function boundedInteger(value: unknown, path: string, min: number, max: number): number {
  if (typeof value !== "number" || !Number.isInteger(value) || value < min || value > max) {
    invalid(`${path} must be an integer between ${min} and ${max}`);
  }
  return value;
}

function parseRunParams(raw: unknown): ParsedRun {
  if (!isRecord(raw)) invalid("agent.run params must be an object");
  const runId = parseRunId(raw.run_id);
  const tools = parseTools(raw.tools);

  let limits: RunLimits = { maxModelCalls: 16, maxToolCalls: 32, timeoutMs: 120_000 };
  if (raw.limits !== undefined) {
    if (!isRecord(raw.limits)) invalid("limits must be an object");
    limits = {
      maxModelCalls:
        raw.limits.max_model_calls === undefined
          ? limits.maxModelCalls
          : boundedInteger(raw.limits.max_model_calls, "limits.max_model_calls", 1, 1000),
      maxToolCalls:
        raw.limits.max_tool_calls === undefined
          ? limits.maxToolCalls
          : boundedInteger(raw.limits.max_tool_calls, "limits.max_tool_calls", 0, 10_000),
      timeoutMs:
        raw.limits.timeout_ms === undefined
          ? limits.timeoutMs
          : boundedInteger(raw.limits.timeout_ms, "limits.timeout_ms", 1, 3_600_000),
    };
  }

  const maxTokens =
    raw.max_tokens === undefined ? 4096 : boundedInteger(raw.max_tokens, "max_tokens", 1, 1_000_000);

  return { runId, messages: raw.messages, tools, limits, maxTokens };
}

function contentStats(message: Message | AssistantMessage): {
  contentTypes: string[];
  textLength: number;
  toolCallCount: number;
} {
  let contentTypes: string[] = [];
  let textLength = 0;
  let toolCallCount = 0;
  const content = (message as { content?: unknown }).content;
  if (typeof content === "string") {
    contentTypes = ["text"];
    textLength = content.length;
  } else if (Array.isArray(content)) {
    contentTypes = content
      .map((part: unknown) => (isRecord(part) && typeof part.type === "string" ? part.type : "unknown"))
      .slice(0, 16);
    for (const part of content) {
      if (!isRecord(part)) continue;
      if (part.type === "text" && typeof part.text === "string") textLength += part.text.length;
      if (part.type === "toolCall") toolCallCount += 1;
    }
  }
  return { contentTypes, textLength, toolCallCount };
}

function stopReasonOf(message: Message | AssistantMessage): string | undefined {
  return message.role === "assistant" ? message.stopReason : undefined;
}

/**
 * Hosts one Pi Agent per agent.run. The Pi Agent and its real loop stay in this
 * process; every provider request and every tool execution is an RPC to Python.
 * Model/tool payloads never appear in agent.event notifications or stderr logs.
 */
export class PiWorker {
  readonly #peer: JsonRpcPeer;
  readonly #maxActiveRuns: number;
  readonly #runs = new Map<string, RunState>();
  readonly #startedAt = Date.now();
  #initialized = false;
  #shuttingDown = false;

  constructor(peer: JsonRpcPeer, options: PiWorkerOptions = {}) {
    const fromEnv = Number.parseInt(process.env.PI_WORKER_MAX_ACTIVE_RUNS ?? "", 10);
    const configured = options.maxActiveRuns ?? (Number.isFinite(fromEnv) ? fromEnv : 16);
    this.#maxActiveRuns = Math.min(256, Math.max(1, configured));
    this.#peer = peer;
  }

  async handleRequest(method: string, params: unknown): Promise<unknown> {
    switch (method) {
      case "worker.initialize":
        return this.#initialize(params);
      case "worker.health":
        return this.#health();
      case "agent.run":
        return this.#runAgent(params);
      case "agent.cancel":
        return this.#cancelAgent(params);
      case "worker.shutdown":
        return this.#shutdown();
      default:
        throw new RpcError(RPC_ERROR.methodNotFound, `method not found: ${method}`);
    }
  }

  abortAll(): void {
    for (const run of this.#runs.values()) {
      run.cancelled = true;
      run.abortRequested = true;
      if (run.timer !== undefined) {
        clearTimeout(run.timer);
        run.timer = undefined;
      }
      run.agent?.abort();
    }
  }

  #initialize(params: unknown): Record<string, unknown> {
    if (params !== undefined && !isRecord(params)) invalid("worker.initialize params must be an object");
    this.#initialized = true;
    return {
      name: "bigfatfish-pi-worker",
      version: WORKER_VERSION,
      protocol_version: PROTOCOL_VERSION,
      pi_agent_core_version: PI_AGENT_CORE_VERSION,
      pi_ai_version: PI_AI_VERSION,
      required_pi_version: REQUIRED_PI_VERSION,
      versions_match_pin: PI_AGENT_CORE_VERSION === REQUIRED_PI_VERSION && PI_AI_VERSION === REQUIRED_PI_VERSION,
      capabilities: {
        concurrent_runs: true,
        cancel: true,
        model_rpc: "model.complete",
        tool_rpc: "tool.execute",
        event_notifications: "agent.event",
      },
    };
  }

  #health(): Record<string, unknown> {
    return {
      status: "ok",
      initialized: this.#initialized,
      shutting_down: this.#shuttingDown,
      uptime_ms: Date.now() - this.#startedAt,
      active_runs: this.#runs.size,
      max_active_runs: this.#maxActiveRuns,
      pi_agent_core_version: PI_AGENT_CORE_VERSION,
      pi_ai_version: PI_AI_VERSION,
    };
  }

  async #runAgent(raw: unknown): Promise<RunResult> {
    if (this.#shuttingDown) {
      throw new RpcError(RPC_ERROR.shuttingDown, "worker is shutting down");
    }
    const parsed = parseRunParams(raw);
    if (this.#runs.has(parsed.runId)) {
      throw new RpcError(RPC_ERROR.duplicateRun, `run_id is already active: ${parsed.runId}`);
    }
    if (this.#runs.size >= this.#maxActiveRuns) {
      throw new RpcError(RPC_ERROR.tooManyRuns, `maximum concurrent runs reached (${this.#maxActiveRuns})`);
    }

    const { systemPrompt, messages } = normalizeRunMessages(parsed.messages);
    const declaredTools = new Map(parsed.tools.map((tool) => [tool.name, tool]));
    const run: RunState = {
      runId: parsed.runId,
      modelId: "python-rpc",
      wireTools: parsed.tools,
      declaredTools,
      limits: parsed.limits,
      counters: { modelCalls: 0, toolCalls: 0 },
      maxTokens: parsed.maxTokens,
      startedAt: Date.now(),
      seq: 0,
      initialMessageCount: 0,
      cancelled: false,
      timedOut: false,
      abortRequested: false,
      finished: false,
    };

    this.#runs.set(run.runId, run);
    try {
      const toolContext: ToolRunContext = {
        runId: run.runId,
        declaredTools,
        limits: run.limits,
        counters: run.counters,
        onFatalLimit: (message: string) => {
          if (run.limitError === undefined) run.limitError = message;
          run.agent?.abort();
        },
      };
      const tools: AgentTool<any>[] = createAgentTools(this.#peer, toolContext);
      const model = createModelDescriptor(run.modelId, parsed.maxTokens);
      const agent = new Agent({
        initialState: {
          ...(systemPrompt === undefined ? {} : { systemPrompt }),
          messages,
          tools,
          model,
          thinkingLevel: "off",
        },
        streamFn: this.#createStreamFn(run),
        toolExecution: "sequential",
      });
      run.agent = agent;
      run.initialMessageCount = agent.state.messages.length;
      agent.subscribe((event: AgentEvent) => {
        this.#forwardEvent(run, event);
      });
      if (run.abortRequested) agent.abort();

      run.timer = setTimeout(() => {
        run.timedOut = true;
        run.abortRequested = true;
        log("warn", "agent.run timed out", { run_id: run.runId, timeout_ms: run.limits.timeoutMs });
        run.agent?.abort();
      }, run.limits.timeoutMs);

      try {
        // The real Pi loop: initialState.messages already holds the Python
        // conversation (system prompt is reattached with tool declarations),
        // so continue() starts from an existing user/toolResult message.
        await agent.continue();
      } catch (error) {
        run.internalError = errorMessage(error);
        log("error", "agent loop failed", {
          run_id: run.runId,
          kind: error instanceof Error ? error.name : typeof error,
        });
      }
    } finally {
      if (run.timer !== undefined) {
        clearTimeout(run.timer);
        run.timer = undefined;
      }
      run.finished = true;
      if (this.#runs.get(run.runId) === run) this.#runs.delete(run.runId);
    }

    return this.#buildResult(run);
  }

  #cancelAgent(raw: unknown): Record<string, unknown> {
    if (!isRecord(raw)) invalid("agent.cancel params must be an object");
    const runId = parseRunId(raw.run_id);
    const run = this.#runs.get(runId);
    if (run === undefined) {
      throw new RpcError(RPC_ERROR.unknownRun, `no active run with run_id: ${runId}`);
    }
    run.cancelled = true;
    run.abortRequested = true;
    run.agent?.abort();
    return { run_id: runId, cancelled: true, status: "cancelling" };
  }

  #shutdown(): Record<string, unknown> {
    this.#shuttingDown = true;
    const active = this.#runs.size;
    this.abortAll();
    log("info", "worker shutdown requested", { active_runs: active });
    return { status: "shutting_down", aborted_runs: active };
  }

  #buildResult(run: RunState): RunResult {
    const agent = run.agent;
    const stateMessages = agent?.state.messages ?? [];
    const newMessages = stateMessages.slice(run.initialMessageCount);
    let assistant: AssistantMessage | undefined;
    for (let index = newMessages.length - 1; index >= 0; index -= 1) {
      const message = newMessages[index];
      if (message !== undefined && message.role === "assistant") {
        assistant = message;
        break;
      }
    }

    const stopReason = assistant?.stopReason ?? null;
    let error: string | undefined;
    let status: RunStatus;

    if (run.timedOut) {
      status = "timeout";
      error = `timeout after ${run.limits.timeoutMs}ms`;
    } else if (run.cancelled) {
      status = "cancelled";
      error = "cancelled by client";
    } else if (run.limitError !== undefined) {
      status = "failed";
      error = run.limitError;
    } else if (run.internalError !== undefined) {
      status = "failed";
      error = run.internalError;
    } else if (assistant?.stopReason === "error" || assistant?.stopReason === "aborted") {
      status = "failed";
      error = assistant.errorMessage ?? `agent stopped with ${assistant.stopReason}`;
    } else {
      status = "completed";
    }

    const result: RunResult = {
      run_id: run.runId,
      status,
      stop_reason: stopReason,
      model_calls: run.counters.modelCalls,
      tool_calls: run.counters.toolCalls,
      elapsed_ms: Date.now() - run.startedAt,
    };
    if (error !== undefined) result.error = error;
    return result;
  }

  #forwardEvent(run: RunState, event: AgentEvent): void {
    run.seq += 1;
    const summary: Record<string, unknown> = {
      run_id: run.runId,
      seq: run.seq,
      type: event.type,
    };

    switch (event.type) {
      case "agent_start":
      case "turn_start":
        break;
      case "agent_end":
        summary.message_count = event.messages.length;
        summary.messageCount = event.messages.length;
        break;
      case "turn_end": {
        const stats = contentStats(event.message);
        const stopReason = stopReasonOf(event.message) ?? null;
        summary.role = event.message.role;
        summary.stop_reason = stopReason;
        summary.stopReason = stopReason;
        summary.tool_result_count = event.toolResults.length;
        summary.toolResultCount = event.toolResults.length;
        summary.content_types = stats.contentTypes;
        summary.contentTypes = stats.contentTypes;
        break;
      }
      case "message_start":
      case "message_end": {
        const stats = contentStats(event.message);
        const isEnd = event.type === "message_end";
        const stopReason = stopReasonOf(event.message) ?? null;
        summary.role = event.message.role;
        summary.content_types = stats.contentTypes;
        summary.contentTypes = stats.contentTypes;
        summary.text_length = stats.textLength;
        summary.textLength = stats.textLength;
        summary.tool_call_count = stats.toolCallCount;
        summary.toolCallCount = stats.toolCallCount;
        if (isEnd) {
          summary.stop_reason = stopReason;
          summary.stopReason = stopReason;
          const hasError = event.message.role === "assistant" && event.message.errorMessage !== undefined;
          const isError = event.message.role === "toolResult" && event.message.isError;
          summary.has_error = hasError;
          summary.hasError = hasError;
          summary.is_error = isError;
          summary.isError = isError;
        }
        break;
      }
      case "message_update": {
        const assistantEvent: AssistantMessageEvent = event.assistantMessageEvent;
        summary.role = event.message.role;
        summary.event_type = assistantEvent.type;
        summary.eventType = assistantEvent.type;
        break;
      }
      case "tool_execution_start":
      case "tool_execution_update":
        summary.tool_call_id = event.toolCallId;
        summary.toolCallId = event.toolCallId;
        summary.tool_name = event.toolName;
        summary.toolName = event.toolName;
        break;
      case "tool_execution_end":
        summary.tool_call_id = event.toolCallId;
        summary.toolCallId = event.toolCallId;
        summary.tool_name = event.toolName;
        summary.toolName = event.toolName;
        summary.is_error = event.isError;
        summary.isError = event.isError;
        summary.duration_ms = event.durationMs ?? null;
        summary.durationMs = event.durationMs ?? null;
        break;
    }

    this.#peer.notify("agent.event", summary);
  }

  #createStreamFn(run: RunState): StreamFn {
    return (_model, context: TranscriptContext, options?: SimpleStreamOptions) => {
      const stream = createAssistantMessageEventStream();
      const signal = options?.signal;

      if (run.limitError !== undefined) {
        emitErrorStream(stream, createAssistantMessage([], "error", run.modelId, run.limitError));
        return stream;
      }
      if (run.counters.modelCalls >= run.limits.maxModelCalls) {
        const message = `model call limit exceeded (max_model_calls=${run.limits.maxModelCalls})`;
        run.limitError = message;
        emitErrorStream(stream, createAssistantMessage([], "error", run.modelId, message));
        return stream;
      }
      if (signal?.aborted === true) {
        emitErrorStream(stream, abortMessage(run.modelId));
        return stream;
      }

      run.counters.modelCalls += 1;
      const callIndex = run.counters.modelCalls;
      const callId = `${run.runId}:model:${callIndex}`;
      const messages = toWireMessages(context.messages);
      void this.#callModel(run, stream, signal, callId, callIndex, messages);
      return stream;
    };
  }

  async #callModel(
    run: RunState,
    stream: AssistantMessageEventStream,
    signal: AbortSignal | undefined,
    callId: string,
    callIndex: number,
    messages: ReturnType<typeof toWireMessages>,
  ): Promise<void> {
    try {
      const params = {
        run_id: run.runId,
        call_id: callId,
        call_index: callIndex,
        model: run.modelId,
        messages,
        tools: toWireTools(run.wireTools),
        max_tokens: run.maxTokens,
      };
      const response = await this.#peer.request(
        "model.complete",
        params,
        signal === undefined ? {} : { signal },
      );
      if (signal?.aborted === true) {
        emitErrorStream(stream, abortMessage(run.modelId));
        return;
      }
      emitCompletionStream(stream, response, run.modelId);
    } catch (error) {
      if (isAbortError(error) || signal?.aborted === true) {
        emitErrorStream(stream, abortMessage(run.modelId));
        return;
      }
      log("warn", "model.complete RPC failed", {
        run_id: run.runId,
        kind: error instanceof Error ? error.name : typeof error,
      });
      emitErrorStream(stream, modelFailureMessage(run.modelId, error));
    }
  }
}
