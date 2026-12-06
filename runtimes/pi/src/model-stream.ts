import type {
  Api,
  AssistantMessage,
  AssistantMessageEventStream,
  JsonObject,
  Model,
  StopReason,
  TextContent,
  ToolCall,
  Usage,
} from "@earendil-works/pi-ai";
import { errorMessage } from "./errors.ts";
import { emptyUsage } from "./messages.ts";

function isRecord(value: unknown): value is Record<string, unknown> {
  return typeof value === "object" && value !== null && !Array.isArray(value);
}

function nonNegativeNumber(value: unknown): number | undefined {
  return typeof value === "number" && Number.isFinite(value) && value >= 0 ? value : undefined;
}

function parseUsage(raw: unknown): Usage {
  const usage = emptyUsage();
  if (!isRecord(raw)) return usage;
  usage.input = nonNegativeNumber(raw.input ?? raw.input_tokens) ?? 0;
  usage.output = nonNegativeNumber(raw.output ?? raw.output_tokens) ?? 0;
  usage.cacheRead = nonNegativeNumber(raw.cache_read ?? raw.cacheRead) ?? 0;
  usage.cacheWrite = nonNegativeNumber(raw.cache_write ?? raw.cacheWrite) ?? 0;
  usage.totalTokens = nonNegativeNumber(raw.totalTokens ?? raw.total_tokens) ?? usage.input + usage.output;
  return usage;
}

export function createAssistantMessage(
  content: (TextContent | ToolCall)[],
  stopReason: StopReason,
  modelId: string,
  error?: string,
  usage: Usage = emptyUsage(),
): AssistantMessage {
  const message: AssistantMessage = {
    role: "assistant",
    content,
    api: "pi-worker-rpc",
    provider: "python-rpc",
    model: modelId,
    usage,
    stopReason,
    timestamp: Date.now(),
  };
  if (error !== undefined) message.errorMessage = error;
  return message;
}

function parseCompletionError(raw: unknown): string | undefined {
  if (!isRecord(raw) || raw.error === undefined || raw.error === null) return undefined;
  if (typeof raw.error === "string") return raw.error;
  if (isRecord(raw.error)) {
    if (typeof raw.error.message === "string") return raw.error.message;
    if (typeof raw.error.code === "string") return `model error: ${raw.error.code}`;
  }
  return "model returned an unspecified error";
}

function parseToolCallArguments(value: unknown): { args: JsonObject; error?: string } {
  if (value === undefined || value === null) return { args: {} };
  if (isRecord(value)) return { args: value as JsonObject };
  if (typeof value === "string") {
    try {
      const parsed: unknown = JSON.parse(value);
      if (isRecord(parsed)) return { args: parsed as JsonObject };
      return { args: {}, error: "tool call arguments must decode to a JSON object" };
    } catch {
      return { args: {}, error: "tool call arguments are not valid JSON" };
    }
  }
  return { args: {}, error: "tool call arguments must be a JSON object" };
}

interface ParsedCompletion {
  message: AssistantMessage;
  terminal: "done" | "error";
}

/**
 * Convert the Python completion shape into a Pi AssistantMessage. This function
 * never calls a provider and never throws for malformed model output; malformed
 * output becomes an error or toolUse message.
 */
function parseCompletion(raw: unknown, defaultModelId: string): ParsedCompletion {
  if (!isRecord(raw)) {
    return {
      message: createAssistantMessage([], "error", defaultModelId, "model completion must be a JSON object"),
      terminal: "error",
    };
  }

  const modelId = typeof raw.model === "string" && raw.model.length > 0 ? raw.model : defaultModelId;
  const usage = parseUsage(raw.usage);
  const explicitError = parseCompletionError(raw);

  if (raw.text !== undefined && typeof raw.text !== "string") {
    return {
      message: createAssistantMessage([], "error", modelId, "model completion text must be a string", usage),
      terminal: "error",
    };
  }
  const text = typeof raw.text === "string" ? raw.text : "";

  const rawCalls = raw.tool_calls ?? raw.toolCalls;
  if (rawCalls !== undefined && !Array.isArray(rawCalls)) {
    return {
      message: createAssistantMessage([], "error", modelId, "model completion tool_calls must be an array", usage),
      terminal: "error",
    };
  }

  const finishReasonRaw = raw.finish_reason ?? raw.finishReason;
  if (finishReasonRaw !== undefined && typeof finishReasonRaw !== "string") {
    return {
      message: createAssistantMessage([], "error", modelId, "model completion finish_reason must be a string", usage),
      terminal: "error",
    };
  }
  const finishReason = typeof finishReasonRaw === "string" ? finishReasonRaw.toLowerCase() : "stop";

  if (explicitError !== undefined) {
    return {
      message: createAssistantMessage([], "error", modelId, explicitError, usage),
      terminal: "error",
    };
  }
  if (finishReason === "error") {
    return {
      message: createAssistantMessage([], "error", modelId, "model returned finish_reason=error", usage),
      terminal: "error",
    };
  }
  if (finishReason === "aborted" || finishReason === "cancelled" || finishReason === "canceled") {
    return {
      message: createAssistantMessage([], "aborted", modelId, "model call was aborted", usage),
      terminal: "error",
    };
  }

  const content: (TextContent | ToolCall)[] = [];
  if (text.length > 0) content.push({ type: "text", text });

  const toolCalls: ToolCall[] = [];
  (rawCalls ?? []).forEach((rawCall, index) => {
    const call: ToolCall = {
      type: "toolCall",
      id:
        isRecord(rawCall) && typeof rawCall.id === "string" && rawCall.id.length > 0
          ? rawCall.id
          : `rpc_call_${index + 1}`,
      name: isRecord(rawCall) && typeof rawCall.name === "string" ? rawCall.name : "",
      arguments: {},
    };
    const parsedArguments = parseToolCallArguments(isRecord(rawCall) ? rawCall.arguments : undefined);
    call.arguments = parsedArguments.args;
    let argumentsError = parsedArguments.error;
    if (call.name.length === 0) argumentsError = "tool call is missing a name";
    if (argumentsError !== undefined) call.argumentsError = argumentsError;
    toolCalls.push(call);
    content.push(call);
  });

  let stopReason: StopReason;
  if (finishReason === "length") {
    stopReason = "length";
  } else if (toolCalls.length > 0) {
    stopReason = "toolUse";
  } else {
    stopReason = "stop";
  }
  if (finishReason === "content_filter" || finishReason === "safety") {
    return {
      message: createAssistantMessage(content, "error", modelId, `model refused the request: ${finishReason}`, usage),
      terminal: "error",
    };
  }
  return {
    message: createAssistantMessage(content, stopReason, modelId, undefined, usage),
    terminal: "done",
  };
}

function cloneContent(content: (TextContent | ToolCall)[]): (TextContent | ToolCall)[] {
  return content.map((part) =>
    part.type === "text" ? { ...part } : { ...part, arguments: { ...part.arguments } },
  );
}

function snapshot(base: AssistantMessage, content: (TextContent | ToolCall)[]): AssistantMessage {
  return { ...base, content: cloneContent(content) };
}

function pushStart(stream: AssistantMessageEventStream, message: AssistantMessage): void {
  const pending: AssistantMessage = {
    ...message,
    content: [],
    stopReason: "pending",
  };
  if (message.errorMessage !== undefined) pending.errorMessage = message.errorMessage;
  stream.push({ type: "start", partial: pending });
}

function emitError(stream: AssistantMessageEventStream, message: AssistantMessage): void {
  pushStart(stream, message);
  stream.push({
    type: "error",
    reason: message.stopReason === "aborted" ? "aborted" : "error",
    error: message,
  });
}

/** Emit a complete Pi stream for an error that happened before any model text. */
export function emitErrorStream(stream: AssistantMessageEventStream, message: AssistantMessage): void {
  emitError(stream, message);
}

function emitEvents(stream: AssistantMessageEventStream, message: AssistantMessage): void {
  const pending = { ...message, content: [], stopReason: "pending" as const };
  stream.push({ type: "start", partial: pending });

  const partialContent: (TextContent | ToolCall)[] = [];
  for (const part of message.content) {
    const contentIndex = partialContent.length;
    if (part.type === "text") {
      const block: TextContent = { type: "text", text: "" };
      partialContent.push(block);
      stream.push({ type: "text_start", contentIndex, partial: snapshot(pending, partialContent) });
      block.text = part.text;
      stream.push({
        type: "text_delta",
        contentIndex,
        delta: part.text,
        partial: snapshot(pending, partialContent),
      });
      stream.push({
        type: "text_end",
        contentIndex,
        content: part.text,
        partial: snapshot(pending, partialContent),
      });
      continue;
    }
    if (part.type !== "toolCall") continue;

    const block: ToolCall = { type: "toolCall", id: part.id, name: part.name, arguments: {} };
    partialContent.push(block);
    stream.push({ type: "toolcall_start", contentIndex, partial: snapshot(pending, partialContent) });
    block.arguments = { ...part.arguments };
    if (part.argumentsError !== undefined) block.argumentsError = part.argumentsError;
    let argsJson = "{}";
    try {
      argsJson = JSON.stringify(part.arguments);
    } catch {
      argsJson = "{}";
    }
    stream.push({
      type: "toolcall_delta",
      contentIndex,
      delta: argsJson,
      partial: snapshot(pending, partialContent),
    });
    stream.push({
      type: "toolcall_end",
      contentIndex,
      toolCall: { ...part, arguments: { ...part.arguments } },
      partial: snapshot(pending, partialContent),
    });
  }

  const reason = message.stopReason;
  if (reason === "stop" || reason === "length" || reason === "toolUse") {
    stream.push({ type: "done", reason, message });
    return;
  }
  emitError(stream, message);
}

/**
 * Turn a Python completion into the exact AssistantMessageEventStream shape the
 * Pi agent loop consumes. Any malformed completion becomes an error stream.
 */
export function emitCompletionStream(
  stream: AssistantMessageEventStream,
  raw: unknown,
  defaultModelId: string,
): void {
  const parsed = parseCompletion(raw, defaultModelId);
  if (parsed.terminal === "error") {
    emitError(stream, parsed.message);
    return;
  }
  emitEvents(stream, parsed.message);
}

export function createModelDescriptor(id: string, maxTokens: number): Model<Api> {
  return {
    id,
    name: "Python RPC model",
    api: "pi-worker-rpc",
    provider: "python-rpc",
    baseUrl: "",
    reasoning: false,
    input: ["text"],
    cost: { input: 0, output: 0, cacheRead: 0, cacheWrite: 0 },
    contextWindow: 128_000,
    maxTokens,
  };
}

export function abortMessage(modelId: string): AssistantMessage {
  return createAssistantMessage([], "aborted", modelId, "operation aborted");
}

export function modelFailureMessage(modelId: string, error: unknown): AssistantMessage {
  return createAssistantMessage([], "error", modelId, errorMessage(error));
}
