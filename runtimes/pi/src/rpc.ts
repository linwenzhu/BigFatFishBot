import { createInterface } from "node:readline";
import type { Interface } from "node:readline";
import { RPC_ERROR, RpcAbortError, RpcError, RpcRequestError, errorMessage } from "./errors.ts";
import { log } from "./log.ts";

export type JsonRpcId = string | number;

export interface JsonRpcRequest {
  jsonrpc: "2.0";
  id: JsonRpcId;
  method: string;
  params?: unknown;
}

export interface JsonRpcNotification {
  jsonrpc: "2.0";
  method: string;
  params?: unknown;
}

export interface JsonRpcSuccess {
  jsonrpc: "2.0";
  id: JsonRpcId;
  result: unknown;
}

export interface JsonRpcFailure {
  jsonrpc: "2.0";
  id: JsonRpcId | null;
  error: {
    code: number;
    message: string;
    data?: unknown;
  };
}

export type RequestHandler = (method: string, params: unknown) => Promise<unknown> | unknown;
export type NotificationHandler = (method: string, params: unknown) => Promise<void> | void;

interface PendingRequest {
  method: string;
  resolve: (value: unknown) => void;
  reject: (reason: unknown) => void;
  cleanup: () => void;
}

function isRecord(value: unknown): value is Record<string, unknown> {
  return typeof value === "object" && value !== null && !Array.isArray(value);
}

function isId(value: unknown): value is JsonRpcId {
  return typeof value === "string" || typeof value === "number";
}

/**
 * Newline-delimited JSON-RPC 2.0 over a pair of streams.
 *
 * Outbound request ids are strings prefixed with "w-" so a worker request can
 * never collide with a numeric id chosen by the Python host. Responses to an
 * unknown or already-aborted call are ignored (and logged at debug level).
 */
export class JsonRpcPeer {
  #input: NodeJS.ReadableStream;
  #output: NodeJS.WritableStream;
  #reader: Interface;
  #handler: RequestHandler = () => {
    throw new RpcError(RPC_ERROR.methodNotFound, "no request handler installed");
  };
  #notificationHandler: NotificationHandler | undefined;
  #pending = new Map<string, PendingRequest>();
  #nextId = 1;
  #closed = false;

  constructor(input: NodeJS.ReadableStream, output: NodeJS.WritableStream) {
    this.#input = input;
    this.#output = output;
    this.#reader = createInterface({ input, crlfDelay: Infinity });
    this.#reader.on("line", (line: string) => {
      this.#handleLine(line);
    });
    this.#reader.on("close", () => {
      this.#markClosed();
    });
    this.#input.on("error", (error: Error) => {
      log("warn", "stdin error", { kind: error.name });
      this.#markClosed();
    });
  }

  get closed(): boolean {
    return this.#closed;
  }

  setRequestHandler(handler: RequestHandler): void {
    this.#handler = handler;
  }

  /** Handle notifications such as Python's fire-and-forget agent.cancel. */
  setNotificationHandler(handler: NotificationHandler): void {
    this.#notificationHandler = handler;
  }

  /** Send a JSON-RPC request to the Python host. */
  request(method: string, params: unknown, options: { signal?: AbortSignal } = {}): Promise<unknown> {
    if (this.#closed) {
      return Promise.reject(new RpcError(RPC_ERROR.peerClosed, "JSON-RPC peer is closed"));
    }

    const id = `w-${this.#nextId++}`;
    const signal = options.signal;
    if (signal?.aborted === true) {
      return Promise.reject(new RpcAbortError(method));
    }

    return new Promise<unknown>((resolve, reject) => {
      let cleanup = () => {};
      if (signal !== undefined) {
        const onAbort = () => {
          const pending = this.#pending.get(id);
          if (pending === undefined) return;
          this.#pending.delete(id);
          pending.cleanup();
          reject(new RpcAbortError(method));
        };
        signal.addEventListener("abort", onAbort, { once: true });
        cleanup = () => {
          signal.removeEventListener("abort", onAbort);
        };
      }

      this.#pending.set(id, {
        method,
        resolve: (value: unknown) => {
          cleanup();
          resolve(value);
        },
        reject: (reason: unknown) => {
          cleanup();
          reject(reason);
        },
        cleanup,
      });

      this.#write({ jsonrpc: "2.0", id, method, params });
    });
  }

  /** Send a JSON-RPC notification to the Python host. Fire and forget. */
  notify(method: string, params: unknown): void {
    if (this.#closed) return;
    this.#write({ jsonrpc: "2.0", method, params });
  }

  close(): void {
    if (this.#closed) return;
    this.#markClosed();
    this.#reader.close();
  }

  #write(message: unknown): void {
    if (this.#closed) return;
    try {
      this.#output.write(`${JSON.stringify(message)}\n`);
    } catch (error) {
      log("error", "failed to serialize outbound JSON-RPC message", { kind: error instanceof Error ? error.name : typeof error });
    }
  }

  #sendResult(id: JsonRpcId, result: unknown): void {
    this.#write({ jsonrpc: "2.0", id, result: result ?? null } satisfies JsonRpcSuccess);
  }

  #sendError(id: JsonRpcId | null, code: number, message: string, data?: unknown): void {
    const error: JsonRpcFailure["error"] = { code, message };
    if (data !== undefined) error.data = data;
    this.#write({ jsonrpc: "2.0", id, error } satisfies JsonRpcFailure);
  }

  #markClosed(): void {
    if (this.#closed) return;
    this.#closed = true;
    for (const pending of this.#pending.values()) {
      pending.reject(new RpcError(RPC_ERROR.peerClosed, "JSON-RPC peer closed before the response arrived"));
    }
    this.#pending.clear();
  }

  #handleLine(rawLine: string): void {
    const line = rawLine.trim();
    if (line.length === 0) return;

    let parsed: unknown;
    try {
      parsed = JSON.parse(line);
    } catch {
      this.#sendError(null, RPC_ERROR.parseError, "parse error");
      return;
    }

    if (!isRecord(parsed)) {
      this.#sendError(null, RPC_ERROR.invalidRequest, "invalid request: expected an object");
      return;
    }
    if (parsed.jsonrpc !== "2.0") {
      this.#sendError(isId(parsed.id) ? parsed.id : null, RPC_ERROR.invalidRequest, "invalid request: jsonrpc must be \"2.0\"");
      return;
    }

    const method = parsed.method;
    const hasId = Object.prototype.hasOwnProperty.call(parsed, "id");
    const id = parsed.id;

    if (method !== undefined) {
      if (typeof method !== "string" || method.length === 0) {
        this.#sendError(hasId && isId(id) ? id : null, RPC_ERROR.invalidRequest, "invalid request: method must be a non-empty string");
        return;
      }
      if (!hasId) {
        const notificationMethod = method;
        if (this.#notificationHandler === undefined) {
          log("debug", "ignoring inbound notification", { method: notificationMethod });
          return;
        }
        void Promise.resolve()
          .then(() => this.#notificationHandler?.(notificationMethod, parsed.params))
          .catch((error: unknown) => {
            log("warn", "notification handler failed", {
              method: notificationMethod,
              kind: error instanceof Error ? error.name : typeof error,
            });
          });
        return;
      }
      if (!isId(id)) {
        this.#sendError(null, RPC_ERROR.invalidRequest, "invalid request: id must be a string or number");
        return;
      }
      void this.#dispatchRequest(id, method, parsed.params);
      return;
    }

    // Response from the Python host to one of our outbound requests.
    if (!hasId || !isId(id)) {
      this.#sendError(null, RPC_ERROR.invalidRequest, "invalid response: missing id");
      return;
    }
    const pending = this.#pending.get(String(id));
    if (pending === undefined) {
      log("debug", "ignoring response for unknown request", { method: "response" });
      return;
    }
    this.#pending.delete(String(id));

    if (Object.prototype.hasOwnProperty.call(parsed, "error")) {
      const error = parsed.error;
      if (!isRecord(error) || typeof error.code !== "number" || typeof error.message !== "string") {
        pending.reject(new RpcRequestError(RPC_ERROR.invalidRequest, "invalid JSON-RPC error response"));
        return;
      }
      pending.reject(new RpcRequestError(error.code, error.message, error.data));
      return;
    }
    if (!Object.prototype.hasOwnProperty.call(parsed, "result")) {
      pending.reject(new RpcRequestError(RPC_ERROR.invalidRequest, "invalid JSON-RPC response: missing result"));
      return;
    }
    pending.resolve(parsed.result);
  }

  async #dispatchRequest(id: JsonRpcId, method: string, params: unknown): Promise<void> {
    try {
      const result = await this.#handler(method, params);
      this.#sendResult(id, result);
    } catch (error) {
      if (error instanceof RpcError) {
        this.#sendError(id, error.code, error.message, error.data);
        return;
      }
      log("error", "request handler failed", { method, kind: error instanceof Error ? error.name : typeof error });
      this.#sendError(id, RPC_ERROR.internalError, "internal error", { detail: errorMessage(error) });
    }
  }
}
