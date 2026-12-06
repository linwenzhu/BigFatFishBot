import type { AgentTool, AgentToolResult } from "@earendil-works/pi-agent-core";
import type { JsonValue } from "@earendil-works/pi-ai";
import type { NormalizedTool } from "./messages.ts";
import type { JsonRpcPeer } from "./rpc.ts";
import { errorMessage, isAbortError } from "./errors.ts";

export interface ToolRunContext {
  runId: string;
  declaredTools: Map<string, NormalizedTool>;
  limits: { maxToolCalls: number };
  counters: { toolCalls: number };
  /** Called once when a worker-side limit makes the run terminal. */
  onFatalLimit: (message: string) => void;
}

function isRecord(value: unknown): value is Record<string, unknown> {
  return typeof value === "object" && value !== null && !Array.isArray(value);
}

function isAborted(signal: AbortSignal | undefined): boolean {
  return signal?.aborted === true;
}

function safeDetails(value: unknown): JsonValue {
  if (value === undefined) return {};
  try {
    const json = JSON.stringify(value);
    if (json === undefined) return {};
    return JSON.parse(json) as JsonValue;
  } catch {
    return {};
  }
}

function result(text: string, details: JsonValue = {}, isError = false): AgentToolResult<JsonValue> {
  return {
    content: [{ type: "text", text }],
    details,
    isError,
  };
}

function errorResult(text: string): AgentToolResult<JsonValue> {
  return result(text, {}, true);
}

/**
 * Build real Pi AgentTool objects. Pi owns schema validation, unknown-tool
 * handling, and the tool-result transcript; this bridge only transfers an
 * already-validated call to Python and validates the response.
 */
export function createAgentTools(peer: JsonRpcPeer, run: ToolRunContext): AgentTool<any>[] {
  return [...run.declaredTools.values()].map((declaration) => {
    const tool: AgentTool<any> = {
      name: declaration.name,
      label: declaration.label,
      description: declaration.description,
      parameters: declaration.parameters,
      execute: async (
        toolCallId: string,
        params: unknown,
        signal?: AbortSignal,
      ): Promise<AgentToolResult<JsonValue>> => {
        if (isAborted(signal)) return errorResult("Operation aborted");
        if (!run.declaredTools.has(declaration.name)) {
          return errorResult(`Tool ${declaration.name} not found`);
        }
        if (!isRecord(params)) {
          return errorResult(`Tool ${declaration.name} received malformed arguments`);
        }
        if (run.counters.toolCalls >= run.limits.maxToolCalls) {
          const message = `tool call limit exceeded (max_tool_calls=${run.limits.maxToolCalls})`;
          run.onFatalLimit(message);
          return errorResult(message);
        }

        run.counters.toolCalls += 1;
        try {
          const response = await peer.request(
            "tool.execute",
            {
              run_id: run.runId,
              tool_call_id: toolCallId,
              name: declaration.name,
              arguments: params,
            },
            signal === undefined ? {} : { signal },
          );

          if (!isRecord(response) || typeof response.content !== "string") {
            return errorResult(`Tool ${declaration.name} returned a malformed result: content must be a string`);
          }
          const isError = response.is_error === true || response.isError === true;
          return result(response.content, safeDetails(response.details), isError);
        } catch (error) {
          if (isAbortError(error) || isAborted(signal)) {
            return errorResult("Operation aborted");
          }
          return errorResult(`Tool ${declaration.name} execution failed: ${errorMessage(error)}`);
        }
      },
    };
    return tool;
  });
}
