import type { AgentMessage } from "@earendil-works/pi-agent-core";
import type {
  AssistantMessage,
  ImageContent,
  JsonObject,
  JsonValue,
  Message,
  StopReason,
  TextContent,
  ToolCall,
  ToolResultMessage,
  Usage,
} from "@earendil-works/pi-ai";
import { RPC_ERROR, RpcError } from "./errors.ts";

export interface WireTextContent {
  type: "text";
  text: string;
}

export interface WireImageContent {
  type: "image";
  data: string;
  mimeType: string;
}

export interface WireToolCall {
  type: "toolCall";
  id: string;
  name: string;
  arguments: JsonObject;
  argumentsError?: string;
}

export type WireAssistantContent = WireTextContent | WireToolCall;
export type WireContent = WireTextContent | WireImageContent;

export type WireMessage =
  | { role: "system"; content: string }
  | { role: "user"; content: string | WireContent[] }
  | { role: "assistant"; content: WireAssistantContent[] }
  | {
      role: "toolResult";
      toolCallId: string;
      toolName: string;
      content: WireContent[];
      isError: boolean;
    };

export interface NormalizedTool {
  name: string;
  label: string;
  description: string;
  parameters: Record<string, unknown>;
}

export function emptyUsage(): Usage {
  return {
    input: 0,
    output: 0,
    cacheRead: 0,
    cacheWrite: 0,
    totalTokens: 0,
    cost: { input: 0, output: 0, cacheRead: 0, cacheWrite: 0, total: 0 },
  };
}

function isRecord(value: unknown): value is Record<string, unknown> {
  return typeof value === "object" && value !== null && !Array.isArray(value);
}

function invalid(message: string): never {
  throw new RpcError(RPC_ERROR.invalidParams, message);
}

function requireString(value: unknown, path: string): string {
  if (typeof value !== "string" || value.length === 0) invalid(`${path} must be a non-empty string`);
  return value;
}

function optionalString(value: unknown, path: string, fallback: string): string {
  if (value === undefined) return fallback;
  if (typeof value !== "string") invalid(`${path} must be a string`);
  return value;
}

function timestampOf(value: unknown): number {
  return typeof value === "number" && Number.isFinite(value) ? value : Date.now();
}

function textFromContent(content: unknown, path: string): string {
  if (typeof content === "string") return content;
  if (!Array.isArray(content)) invalid(`${path}.content must be a string or an array of text parts`);
  let text = "";
  for (const part of content) {
    if (!isRecord(part) || part.type !== "text" || typeof part.text !== "string") {
      invalid(`${path}.content must contain only text parts`);
    }
    text += part.text;
  }
  return text;
}

function parseContentPart(value: unknown, path: string): WireContent {
  if (!isRecord(value) || typeof value.type !== "string") {
    invalid(`${path} must be a content object`);
  }
  if (value.type === "text") {
    if (typeof value.text !== "string") invalid(`${path}.text must be a string`);
    return { type: "text", text: value.text };
  }
  if (value.type === "image") {
    if (typeof value.data !== "string" || typeof value.mimeType !== "string") {
      invalid(`${path} image content requires data and mimeType strings`);
    }
    return { type: "image", data: value.data, mimeType: value.mimeType };
  }
  invalid(`${path}.type must be "text" or "image"`);
}

function parseToolCall(value: unknown, path: string, index: number): ToolCall {
  if (!isRecord(value)) invalid(`${path} must be an object`);
  const id = typeof value.id === "string" && value.id.length > 0 ? value.id : `history_call_${index + 1}`;
  const name = requireString(value.name, `${path}.name`);
  let args: JsonObject;
  if (isRecord(value.arguments)) {
    args = value.arguments as JsonObject;
  } else if (typeof value.arguments === "string") {
    try {
      const parsed: unknown = JSON.parse(value.arguments);
      if (!isRecord(parsed)) invalid(`${path}.arguments must decode to an object`);
      args = parsed as JsonObject;
    } catch {
      invalid(`${path}.arguments must be a JSON object or a JSON object string`);
    }
  } else {
    invalid(`${path}.arguments must be an object`);
  }
  const call: ToolCall = { type: "toolCall", id, name, arguments: args };
  if (typeof value.argumentsError === "string") call.argumentsError = value.argumentsError;
  return call;
}

function parseAssistantMessage(raw: Record<string, unknown>, path: string): AssistantMessage {
  const rawContent = raw.content;
  const parts: unknown[] = typeof rawContent === "string" ? [{ type: "text", text: rawContent }] : Array.isArray(rawContent) ? rawContent : invalid(`${path}.content must be a string or array`);

  const content: (TextContent | ToolCall)[] = [];
  parts.forEach((part, index) => {
    if (!isRecord(part)) invalid(`${path}.content[${index}] must be an object`);
    if (part.type === "text") {
      if (typeof part.text !== "string") invalid(`${path}.content[${index}].text must be a string`);
      content.push({ type: "text", text: part.text });
      return;
    }
    if (part.type === "toolCall") {
      content.push(parseToolCall(part, `${path}.content[${index}]`, index));
      return;
    }
    invalid(`${path}.content[${index}].type must be "text" or "toolCall"`);
  });

  const stopReason: StopReason = content.some((part) => part.type === "toolCall") ? "toolUse" : "stop";
  return {
    role: "assistant",
    content,
    api: "pi-worker-rpc",
    provider: "python-rpc",
    model: "python-rpc",
    usage: emptyUsage(),
    stopReason,
    timestamp: timestampOf(raw.timestamp),
  };
}

function parseToolResult(raw: Record<string, unknown>, path: string): ToolResultMessage {
  const toolCallId = requireString(raw.toolCallId, `${path}.toolCallId`);
  const toolName = requireString(raw.toolName, `${path}.toolName`);
  if (typeof raw.isError !== "boolean") invalid(`${path}.isError must be a boolean`);

  let content: (TextContent | ImageContent)[];
  if (typeof raw.content === "string") {
    content = [{ type: "text", text: raw.content }];
  } else if (Array.isArray(raw.content)) {
    content = raw.content.map((part, index) => {
      const parsed = parseContentPart(part, `${path}.content[${index}]`);
      return parsed;
    });
  } else {
    invalid(`${path}.content must be a string or an array`);
  }

  const message: ToolResultMessage = {
    role: "toolResult",
    toolCallId,
    toolName,
    content,
    isError: raw.isError,
    timestamp: timestampOf(raw.timestamp),
  };
  if (isRecord(raw.details)) message.details = raw.details as JsonValue;
  return message;
}

function parseUserMessage(raw: Record<string, unknown>, path: string): AgentMessage {
  const rawContent = raw.content;
  if (typeof rawContent === "string") {
    return { role: "user", content: rawContent, timestamp: timestampOf(raw.timestamp) };
  }
  if (!Array.isArray(rawContent)) invalid(`${path}.content must be a string or array`);
  return {
    role: "user",
    content: rawContent.map((part, index) => parseContentPart(part, `${path}.content[${index}]`)),
    timestamp: timestampOf(raw.timestamp),
  };
}

/**
 * Validate the Pi-compatible message array from agent.run and split the leading
 * system message into initialState.systemPrompt so the Pi Agent can attach tool
 * declarations to it.
 */
export function normalizeRunMessages(
  rawMessages: unknown,
): { systemPrompt: string | undefined; messages: AgentMessage[] } {
  if (!Array.isArray(rawMessages) || rawMessages.length === 0) {
    invalid("messages must be a non-empty array");
  }
  if (rawMessages.length > 2000) invalid("messages exceeds the 2000 message limit");

  const messages: AgentMessage[] = [];
  let systemPrompt: string | undefined;

  rawMessages.forEach((raw, index) => {
    const path = `messages[${index}]`;
    if (!isRecord(raw) || typeof raw.role !== "string") invalid(`${path} must be an object with a role`);
    switch (raw.role) {
      case "system": {
        const text = textFromContent(raw.content, path);
        if (index === 0 && rawMessages.length > 1) {
          systemPrompt = text;
        } else {
          messages.push({ role: "system", content: text, timestamp: timestampOf(raw.timestamp) });
        }
        break;
      }
      case "user":
        messages.push(parseUserMessage(raw, path));
        break;
      case "assistant":
        messages.push(parseAssistantMessage(raw, path));
        break;
      case "toolResult":
        messages.push(parseToolResult(raw, path));
        break;
      default:
        invalid(`${path}.role must be system, user, assistant, or toolResult`);
    }
  });

  const last = messages[messages.length - 1];
  if (last === undefined) {
    invalid("messages must contain at least one user or toolResult message");
  }
  if (last.role !== "user" && last.role !== "toolResult") {
    invalid("the final message must be a user or toolResult message; agent.continue() cannot start from assistant or system");
  }
  return { systemPrompt, messages };
}

export function parseTools(rawTools: unknown): NormalizedTool[] {
  if (rawTools === undefined) return [];
  if (!Array.isArray(rawTools)) invalid("tools must be an array");
  if (rawTools.length > 128) invalid("tools exceeds the 128 tool limit");

  const tools: NormalizedTool[] = [];
  const seen = new Set<string>();
  rawTools.forEach((raw, index) => {
    const path = `tools[${index}]`;
    if (!isRecord(raw)) invalid(`${path} must be an object`);
    const name = requireString(raw.name, `${path}.name`);
    if (seen.has(name)) invalid(`duplicate tool name: ${name}`);
    seen.add(name);
    const label = optionalString(raw.label, `${path}.label`, name);
    const description = optionalString(raw.description, `${path}.description`, "");
    if (!isRecord(raw.parameters)) invalid(`${path}.parameters must be a JSON Schema object`);

    let parameters: Record<string, unknown>;
    try {
      parameters = JSON.parse(JSON.stringify(raw.parameters)) as Record<string, unknown>;
    } catch {
      invalid(`${path}.parameters must be JSON-serializable`);
    }
    tools.push({ name, label, description, parameters });
  });
  return tools;
}

function systemMessageText(message: { content: string | TextContent[]; sections?: Record<string, string | null> }): string {
  const base =
    typeof message.content === "string"
      ? message.content
      : message.content
          .filter((part): part is TextContent => part.type === "text")
          .map((part) => part.text)
          .join("");
  const sections = message.sections ?? {};
  const sectionText = Object.values(sections)
    .filter((value): value is string => typeof value === "string")
    .join("\n\n");
  return sectionText.length > 0 ? `${base}\n\n${sectionText}` : base;
}

/** Convert Pi messages from the agent transcript into the stdio wire shape. */
export function toWireMessages(messages: readonly Message[]): WireMessage[] {
  const wire: WireMessage[] = [];
  for (const message of messages) {
    switch (message.role) {
      case "system":
        wire.push({ role: "system", content: systemMessageText(message) });
        break;
      case "user": {
        if (typeof message.content === "string") {
          wire.push({ role: "user", content: message.content });
        } else {
          wire.push({
            role: "user",
            content: message.content.map((part) =>
              part.type === "text"
                ? { type: "text" as const, text: part.text }
                : { type: "image" as const, data: part.data, mimeType: part.mimeType },
            ),
          });
        }
        break;
      }
      case "assistant": {
        const content: WireAssistantContent[] = [];
        for (const part of message.content) {
          if (part.type === "text") {
            content.push({ type: "text", text: part.text });
          } else if (part.type === "toolCall") {
            const call: WireToolCall = {
              type: "toolCall",
              id: part.id,
              name: part.name,
              arguments: part.arguments,
            };
            if (part.argumentsError !== undefined) call.argumentsError = part.argumentsError;
            content.push(call);
          }
        }
        wire.push({ role: "assistant", content });
        break;
      }
      case "toolResult":
        wire.push({
          role: "toolResult",
          toolCallId: message.toolCallId,
          toolName: message.toolName,
          content: message.content.map((part) =>
            part.type === "text"
              ? { type: "text" as const, text: part.text }
              : { type: "image" as const, data: part.data, mimeType: part.mimeType },
          ),
          isError: message.isError,
        });
        break;
    }
  }
  return wire;
}

export function toWireTools(tools: readonly NormalizedTool[]): NormalizedTool[] {
  return tools.map((tool) => ({
    name: tool.name,
    label: tool.label,
    description: tool.description,
    parameters: tool.parameters,
  }));
}
