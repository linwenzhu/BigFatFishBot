/** JSON-RPC and transport error types shared by the worker. */

export const RPC_ERROR = {
  parseError: -32700,
  invalidRequest: -32600,
  methodNotFound: -32601,
  invalidParams: -32602,
  internalError: -32603,
  /** Worker-specific range. */
  duplicateRun: -32001,
  unknownRun: -32002,
  tooManyRuns: -32003,
  shuttingDown: -32004,
  peerClosed: -32005,
} as const;

export class RpcError extends Error {
  readonly code: number;
  readonly data: unknown;

  constructor(code: number, message: string, data?: unknown) {
    super(message);
    this.name = "RpcError";
    this.code = code;
    this.data = data;
  }
}

/** A remote JSON-RPC error response. */
export class RpcRequestError extends Error {
  readonly code: number;
  readonly data: unknown;

  constructor(code: number, message: string, data?: unknown) {
    super(message);
    this.name = "RpcRequestError";
    this.code = code;
    this.data = data;
  }
}

/** A locally aborted outbound request (timeout, agent cancel, shutdown). */
export class RpcAbortError extends Error {
  constructor(method: string) {
    super(`request aborted: ${method}`);
    this.name = "AbortError";
  }
}

export function isAbortError(error: unknown): boolean {
  return error instanceof RpcAbortError || (error instanceof Error && error.name === "AbortError");
}

export function errorMessage(error: unknown): string {
  if (error instanceof Error) return error.message;
  if (typeof error === "string") return error;
  return "unknown error";
}
