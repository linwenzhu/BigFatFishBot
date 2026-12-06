import { spawn } from "node:child_process";
import type { ChildProcessWithoutNullStreams } from "node:child_process";
import { createInterface } from "node:readline";
import type { Interface } from "node:readline";
import { dirname } from "node:path";
import { fileURLToPath } from "node:url";

const WORKER_ROOT = dirname(dirname(dirname(fileURLToPath(import.meta.url))));

export type JsonRecord = Record<string, unknown>;

export interface ModelCompleteParams extends JsonRecord {
  run_id: string;
  call_id: string;
  call_index: number;
  model: string;
  messages: JsonRecord[];
  tools: JsonRecord[];
  max_tokens: number;
}

export interface ToolExecuteParams extends JsonRecord {
  run_id: string;
  tool_call_id: string;
  name: string;
  arguments: JsonRecord;
}

export interface AgentEventNotification extends JsonRecord {
  run_id: string;
  seq: number;
  type: string;
}

export class RpcRemoteError extends Error {
  readonly code: number;
  constructor(code: number, message: string) {
    super(message);
    this.name = "RpcRemoteError";
    this.code = code;
  }
}

export type ModelHandler = (params: ModelCompleteParams) => unknown | Promise<unknown>;
export type ToolHandler = (params: ToolExecuteParams) => unknown | Promise<unknown>;

interface Pending {
  resolve: (value: unknown) => void;
  reject: (reason: unknown) => void;
}

function isRecord(value: unknown): value is JsonRecord {
  return typeof value === "object" && value !== null && !Array.isArray(value);
}

function delay(ms: number): Promise<void> {
  return new Promise((resolve) => {
    setTimeout(resolve, ms);
  });
}

function withoutProviderKeys(): NodeJS.ProcessEnv {
  const env: NodeJS.ProcessEnv = { ...process.env, PI_WORKER_LOG_LEVEL: "silent" };
  for (const key of Object.keys(env)) {
    if (
      key.endsWith("_API_KEY") ||
      key === "OPENAI_API_KEY" ||
      key === "ANTHROPIC_API_KEY" ||
      key === "GOOGLE_API_KEY" ||
      key === "GEMINI_API_KEY"
    ) {
      delete env[key];
    }
  }
  return env;
}

/**
 * Spawns the real worker and acts as the Python host: it answers model.complete
 * and tool.execute, and records agent.event notifications.
 */
export class WorkerClient {
  readonly modelRequests: ModelCompleteParams[] = [];
  readonly toolRequests: ToolExecuteParams[] = [];
  readonly notifications: AgentEventNotification[] = [];
  readonly protocolErrors: string[] = [];
  stderr = "";
  exitCode: number | null = null;

  modelHandler: ModelHandler = () => {
    throw new RpcRemoteError(-32000, "test did not install a model handler");
  };
  toolHandler: ToolHandler = () => {
    throw new RpcRemoteError(-32000, "test did not install a tool handler");
  };

  #child: ChildProcessWithoutNullStreams;
  #reader: Interface;
  #pending = new Map<number, Pending>();
  #nextId = 1;
  #closed = false;

  constructor() {
    this.#child = spawn(process.execPath, ["src/main.ts"], {
      cwd: WORKER_ROOT,
      env: withoutProviderKeys(),
      stdio: ["pipe", "pipe", "pipe"],
    });
    this.#reader = createInterface({ input: this.#child.stdout, crlfDelay: Infinity });
    this.#reader.on("line", (line: string) => {
      this.#handleLine(line);
    });
    this.#child.stderr.on("data", (chunk: Buffer) => {
      this.stderr += chunk.toString("utf8");
    });
    this.#child.stdin.on("error", () => {
      // EPIPE is expected when the worker exits while a test is tearing down.
    });
    this.#child.on("exit", (code) => {
      this.exitCode = code;
    });
  }

  request(method: string, params: unknown, timeoutMs = 10_000): Promise<unknown> {
    if (this.#closed) return Promise.reject(new Error("client closed"));
    const id = this.#nextId++;
    return new Promise<unknown>((resolve, reject) => {
      const timer = setTimeout(() => {
        this.#pending.delete(id);
        reject(new Error(`RPC timeout: ${method} (${timeoutMs}ms)`));
      }, timeoutMs);
      this.#pending.set(id, {
        resolve: (value) => {
          clearTimeout(timer);
          resolve(value);
        },
        reject: (reason) => {
          clearTimeout(timer);
          reject(reason);
        },
      });
      this.#send({ jsonrpc: "2.0", id, method, params });
    });
  }

  run(params: JsonRecord, timeoutMs = 10_000): Promise<unknown> {
    return this.request("agent.run", params, timeoutMs);
  }

  cancel(runId: string): Promise<unknown> {
    return this.request("agent.cancel", { run_id: runId });
  }

  async initialize(): Promise<JsonRecord> {
    const result = await this.request("worker.initialize", { protocol_version: "1.0" });
    return result as JsonRecord;
  }

  async health(): Promise<JsonRecord> {
    const result = await this.request("worker.health", {});
    return result as JsonRecord;
  }

  notify(method: string, params: unknown): void {
    this.#send({ jsonrpc: "2.0", method, params });
  }

  async waitForModelRequests(runId: string, count = 1, timeoutMs = 3000): Promise<ModelCompleteParams> {
    const deadline = Date.now() + timeoutMs;
    while (Date.now() < deadline) {
      const calls = this.modelRequests.filter((request) => request.run_id === runId);
      if (calls.length >= count) return calls[count - 1] as ModelCompleteParams;
      await delay(2);
    }
    throw new Error(`timed out waiting for model call ${count} of run ${runId}`);
  }

  async waitForNotifications(runId: string, type: string, count = 1, timeoutMs = 3000): Promise<AgentEventNotification> {
    const deadline = Date.now() + timeoutMs;
    while (Date.now() < deadline) {
      const events = this.notifications.filter((event) => event.run_id === runId && event.type === type);
      if (events.length >= count) return events[count - 1] as AgentEventNotification;
      await delay(2);
    }
    throw new Error(`timed out waiting for ${count} ${type} event(s) of run ${runId}`);
  }

  eventsFor(runId: string): AgentEventNotification[] {
    return this.notifications.filter((event) => event.run_id === runId);
  }

  async assertNoNonJsonStdout(): Promise<void> {
    if (this.protocolErrors.length > 0) {
      throw new Error(`worker wrote non-JSON stdout:\n${this.protocolErrors.join("\n")}`);
    }
  }

  async close(): Promise<void> {
    if (this.#closed) return;
    if (this.exitCode === null) {
      try {
        const shutdown = this.request("worker.shutdown", {}, 1500).catch(() => undefined);
        await Promise.race([shutdown, delay(1600)]);
      } catch {
        // The worker may already be gone.
      }
    }
    this.#closed = true;
    await new Promise<void>((resolve) => {
      if (this.exitCode !== null) {
        resolve();
        return;
      }
      const timer = setTimeout(() => {
        this.#child.kill("SIGKILL");
        resolve();
      }, 2000);
      this.#child.once("exit", () => {
        clearTimeout(timer);
        resolve();
      });
    });
    this.#reader.close();
    if (this.exitCode !== 0) {
      throw new Error(`worker exited with ${String(this.exitCode)}\nstderr:\n${this.stderr}`);
    }
  }

  #send(message: unknown): void {
    this.#child.stdin.write(`${JSON.stringify(message)}\n`);
  }

  #handleLine(line: string): void {
    const trimmed = line.trim();
    if (trimmed.length === 0) return;

    let message: unknown;
    try {
      message = JSON.parse(trimmed);
    } catch {
      this.protocolErrors.push(trimmed);
      return;
    }
    if (!isRecord(message) || message.jsonrpc !== "2.0") {
      this.protocolErrors.push(trimmed);
      return;
    }

    const method = message.method;
    if (typeof method === "string") {
      const id = message.id;
      if (method === "model.complete") {
        const params = message.params as ModelCompleteParams;
        this.modelRequests.push(params);
        if (typeof id === "string" || typeof id === "number") {
          void this.#dispatchRemote(id, this.modelHandler, params);
        }
        return;
      }
      if (method === "tool.execute") {
        const params = message.params as ToolExecuteParams;
        this.toolRequests.push(params);
        if (typeof id === "string" || typeof id === "number") {
          void this.#dispatchRemote(id, this.toolHandler, params);
        }
        return;
      }
      if (method === "agent.event" && isRecord(message.params)) {
        this.notifications.push(message.params as AgentEventNotification);
        return;
      }
      if (typeof id === "string" || typeof id === "number") {
        this.#send({ jsonrpc: "2.0", id, error: { code: -32601, message: `unexpected method ${method}` } });
      }
      return;
    }

    const id = message.id;
    if (typeof id !== "number") {
      this.protocolErrors.push(trimmed);
      return;
    }
    const pending = this.#pending.get(id);
    if (pending === undefined) return;
    this.#pending.delete(id);
    if (isRecord(message.error)) {
      const code = typeof message.error.code === "number" ? message.error.code : -32603;
      const text = typeof message.error.message === "string" ? message.error.message : "remote error";
      pending.reject(new RpcRemoteError(code, text));
      return;
    }
    pending.resolve(message.result);
  }

  async #dispatchRemote(
    id: string | number,
    handler: ModelHandler | ToolHandler,
    params: ModelCompleteParams | ToolExecuteParams,
  ): Promise<void> {
    try {
      const invoke = handler as (value: unknown) => unknown | Promise<unknown>;
      const result = await invoke(params);
      this.#send({ jsonrpc: "2.0", id, result: result ?? null });
    } catch (error) {
      if (error instanceof RpcRemoteError) {
        this.#send({ jsonrpc: "2.0", id, error: { code: error.code, message: error.message } });
      } else {
        this.#send({
          jsonrpc: "2.0",
          id,
          error: { code: -32603, message: error instanceof Error ? error.message : String(error) },
        });
      }
    }
  }
}

export function completion(overrides: JsonRecord = {}): JsonRecord {
  const toolCalls = Array.isArray(overrides.tool_calls) ? overrides.tool_calls : [];
  const finishReason =
    overrides.finish_reason ?? (toolCalls.length > 0 ? "tool_calls" : "stop");
  return {
    text: "",
    tool_calls: toolCalls,
    usage: { input: 10, output: 5 },
    model: "fake-model",
    finish_reason: finishReason,
    ...overrides,
  };
}

export function toolCall(id: string, name: string, args: JsonRecord = {}): JsonRecord {
  return { id, name, arguments: args };
}

export function asRecord(value: unknown): JsonRecord {
  if (!isRecord(value)) throw new Error(`expected object, got ${typeof value}`);
  return value;
}

export function asArray(value: unknown): unknown[] {
  if (!Array.isArray(value)) throw new Error(`expected array, got ${typeof value}`);
  return value;
}
