import test from "node:test";
import assert from "node:assert/strict";
import { WorkerClient, RpcRemoteError, asRecord, asArray, completion, toolCall } from "./helpers/harness.ts";
import type { JsonRecord } from "./helpers/harness.ts";

function assertNoRawPayload(value: unknown, path = "notification"): void {
  if (Array.isArray(value)) {
    value.forEach((entry, index) => {
      assertNoRawPayload(entry, `${path}[${index}]`);
    });
    return;
  }
  if (typeof value !== "object" || value === null) return;
  for (const [key, child] of Object.entries(value)) {
    assert.ok(
      !["text", "delta", "args", "arguments", "result", "message", "messages", "partial", "content", "error"].includes(key),
      `${path} leaks private payload key ${key}`,
    );
    assertNoRawPayload(child, `${path}.${key}`);
  }
}

function runParams(runId: string, messages: unknown[], tools: unknown[] = [], extra: JsonRecord = {}): JsonRecord {
  return {
    run_id: runId,
    messages,
    tools,
    limits: { max_model_calls: 8, max_tool_calls: 8, timeout_ms: 5000 },
    max_tokens: 512,
    ...extra,
  };
}

test("single text completion runs through the real Pi Agent loop", async (t) => {
  const client = new WorkerClient();
  t.after(async () => {
    await client.close();
  });
  const info = await client.initialize();
  assert.equal(info.pi_agent_core_version, "1.8.0");
  assert.equal(info.pi_ai_version, "1.8.0");

  client.modelHandler = () => completion({ text: "hello from fake model", usage: { input: 11, output: 7 } });
  const result = asRecord(
    await client.run(runParams("run-text", [{ role: "user", content: "private prompt" }])),
  );

  assert.equal(result.status, "completed");
  assert.equal(result.stop_reason, "stop");
  assert.equal(result.model_calls, 1);
  assert.equal(result.tool_calls, 0);
  assert.equal(typeof result.elapsed_ms, "number");
  assert.equal(result.error, undefined);

  assert.equal(client.modelRequests.length, 1);
  const request = client.modelRequests[0];
  assert.ok(request);
  assert.equal(request.run_id, "run-text");
  assert.equal(request.call_index, 1);
  assert.equal(request.max_tokens, 512);
  assert.deepEqual(request.tools, []);
  assert.equal(request.messages.length, 1);
  assert.equal(request.messages[0]?.role, "user");
  assert.equal(request.messages[0]?.content, "private prompt");

  const events = client.eventsFor("run-text");
  assert.ok(events.some((event) => event.type === "agent_start"));
  assert.ok(events.some((event) => event.type === "agent_end"));
  assert.ok(events.some((event) => event.type === "message_end" && event.role === "assistant"));
  const seqs = events.map((event) => event.seq);
  assert.deepEqual(seqs, seqs.map((_, index) => index + 1));
  for (const event of events) assertNoRawPayload(event);

  await client.assertNoNonJsonStdout();
});

test("one tool call: model -> tool.execute -> toolResult -> model", async (t) => {
  const client = new WorkerClient();
  t.after(async () => {
    await client.close();
  });
  await client.initialize();

  let modelCalls = 0;
  client.modelHandler = () => {
    modelCalls += 1;
    if (modelCalls === 1) return completion({ tool_calls: [toolCall("call-1", "echo", { value: "abc" })] });
    return completion({ text: "finished" });
  };
  client.toolHandler = () => ({ content: "echo:abc", details: { length: 3 } });

  const tools = [
    {
      name: "echo",
      label: "Echo",
      description: "Echo a value",
      parameters: { type: "object", properties: { value: { type: "string" } }, required: ["value"] },
    },
  ];
  const result = asRecord(
    await client.run(runParams("run-tool", [{ role: "system", content: "be nice" }, { role: "user", content: "echo" }], tools)),
  );

  assert.equal(result.status, "completed");
  assert.equal(result.stop_reason, "stop");
  assert.equal(result.model_calls, 2);
  assert.equal(result.tool_calls, 1);

  assert.equal(client.modelRequests.length, 2);
  const firstRequest = client.modelRequests[0];
  assert.ok(firstRequest);
  assert.equal(firstRequest.messages[0]?.role, "system");
  assert.equal(firstRequest.messages[0]?.content, "be nice");
  assert.equal(asRecord(asArray(firstRequest.tools)[0]).name, "echo");

  assert.equal(client.toolRequests.length, 1);
  const toolRequest = client.toolRequests[0];
  assert.ok(toolRequest);
  assert.equal(toolRequest.run_id, "run-tool");
  assert.equal(toolRequest.tool_call_id, "call-1");
  assert.equal(toolRequest.name, "echo");
  assert.deepEqual(toolRequest.arguments, { value: "abc" });

  const secondRequest = client.modelRequests[1];
  assert.ok(secondRequest);
  const messages = secondRequest.messages;
  const assistant = messages.find((message) => message.role === "assistant");
  assert.ok(assistant);
  const assistantContent = asArray(assistant.content);
  assert.equal(asRecord(assistantContent[0]).type, "toolCall");
  assert.equal(asRecord(assistantContent[0]).name, "echo");
  const toolResult = messages.find((message) => message.role === "toolResult");
  assert.ok(toolResult);
  assert.equal(toolResult.toolCallId, "call-1");
  assert.equal(toolResult.toolName, "echo");
  assert.equal(toolResult.isError, false);
  assert.deepEqual(asRecord(asArray(toolResult.content)[0]), { type: "text", text: "echo:abc" });

  const toolStart = await client.waitForNotifications("run-tool", "tool_execution_start");
  assert.equal(toolStart.tool_name, "echo");
  assert.equal(toolStart.toolName, "echo");
  assert.equal(toolStart.tool_call_id, "call-1");
  assert.equal(toolStart.toolCallId, "call-1");
  const toolEnd = await client.waitForNotifications("run-tool", "tool_execution_end");
  assert.equal(toolEnd.is_error, false);
  assert.equal(toolEnd.isError, false);
  assert.equal(toolEnd.tool_name, "echo");
  assert.equal(toolEnd.toolName, "echo");
  for (const event of client.eventsFor("run-tool")) assertNoRawPayload(event);
});

test("two sequential tool calls", async (t) => {
  const client = new WorkerClient();
  t.after(async () => {
    await client.close();
  });
  await client.initialize();

  let modelCalls = 0;
  client.modelHandler = () => {
    modelCalls += 1;
    if (modelCalls === 1) return completion({ tool_calls: [toolCall("call-a", "tool_a", { step: 1 })] });
    if (modelCalls === 2) return completion({ tool_calls: [toolCall("call-b", "tool_b", { step: 2 })] });
    return completion({ text: "both done" });
  };
  client.toolHandler = (params) => ({ content: `${params.name}-ok` });

  const tools = [
    { name: "tool_a", label: "A", description: "first", parameters: { type: "object", properties: { step: { type: "number" } } } },
    { name: "tool_b", label: "B", description: "second", parameters: { type: "object", properties: { step: { type: "number" } } } },
  ];
  const result = asRecord(
    await client.run(runParams("run-two-tools", [{ role: "user", content: "two steps" }], tools)),
  );

  assert.equal(result.status, "completed");
  assert.equal(result.model_calls, 3);
  assert.equal(result.tool_calls, 2);
  assert.deepEqual(
    client.toolRequests.map((request) => request.name),
    ["tool_a", "tool_b"],
  );

  const thirdRequest = client.modelRequests[2];
  assert.ok(thirdRequest);
  const results = thirdRequest.messages.filter((message) => message.role === "toolResult");
  assert.equal(results.length, 2);
  assert.equal(results[0]?.toolCallId, "call-a");
  assert.equal(results[1]?.toolCallId, "call-b");
  assert.equal(asRecord(asArray(results[0]?.content)[0]).text, "tool_a-ok");
  assert.equal(asRecord(asArray(results[1]?.content)[0]).text, "tool_b-ok");
});

test("tool error result roundtrips as isError and unknown tools never execute", async (t) => {
  const client = new WorkerClient();
  t.after(async () => {
    await client.close();
  });
  await client.initialize();

  let modelCalls = 0;
  client.modelHandler = () => {
    modelCalls += 1;
    if (modelCalls === 1) return completion({ tool_calls: [toolCall("call-err", "failing", {})] });
    if (modelCalls === 2) return completion({ tool_calls: [toolCall("call-unknown", "missing_tool", {})] });
    return completion({ text: "recovered" });
  };
  client.toolHandler = () => ({ content: "tool failed on purpose", is_error: true });

  const tools = [
    { name: "failing", label: "Failing", description: "always fails", parameters: { type: "object", properties: {} } },
  ];
  const result = asRecord(
    await client.run(runParams("run-errors", [{ role: "user", content: "go" }], tools)),
  );

  assert.equal(result.status, "completed");
  assert.equal(result.model_calls, 3);
  assert.equal(result.tool_calls, 1);
  assert.equal(client.toolRequests.length, 1, "unknown tool must not reach Python");

  const secondRequest = client.modelRequests[1];
  assert.ok(secondRequest);
  const errorResult = secondRequest.messages.find((message) => message.role === "toolResult");
  assert.ok(errorResult);
  assert.equal(errorResult.isError, true);
  assert.deepEqual(asRecord(asArray(errorResult.content)[0]), { type: "text", text: "tool failed on purpose" });

  const thirdRequest = client.modelRequests[2];
  assert.ok(thirdRequest);
  const unknownResult = thirdRequest.messages.filter((message) => message.role === "toolResult").at(-1);
  assert.ok(unknownResult);
  assert.equal(unknownResult.isError, true);
  assert.match(String(asRecord(asArray(unknownResult.content)[0]).text), /Tool missing_tool not found/);
});

test("malformed tool response becomes an error tool result", async (t) => {
  const client = new WorkerClient();
  t.after(async () => {
    await client.close();
  });
  await client.initialize();

  let modelCalls = 0;
  client.modelHandler = () => {
    modelCalls += 1;
    if (modelCalls === 1) return completion({ tool_calls: [toolCall("call-malformed", "echo", {})] });
    return completion({ text: "ok" });
  };
  client.toolHandler = () => ({ content: 42 });

  const tools = [{ name: "echo", label: "Echo", description: "echo", parameters: { type: "object", properties: {} } }];
  const result = asRecord(
    await client.run(runParams("run-malformed", [{ role: "user", content: "go" }], tools)),
  );
  assert.equal(result.status, "completed");
  assert.equal(result.model_calls, 2);
  assert.equal(result.tool_calls, 1);

  const secondRequest = client.modelRequests[1];
  assert.ok(secondRequest);
  const toolResult = secondRequest.messages.find((message) => message.role === "toolResult");
  assert.ok(toolResult);
  assert.equal(toolResult.isError, true);
  assert.match(String(asRecord(asArray(toolResult.content)[0]).text), /malformed result/);
});

test("model error does not throw out of the stream function", async (t) => {
  const client = new WorkerClient();
  t.after(async () => {
    await client.close();
  });
  await client.initialize();

  client.modelHandler = () => ({ error: { message: "provider exploded" } });
  const result = asRecord(
    await client.run(runParams("run-model-error", [{ role: "user", content: "go" }])),
  );

  assert.equal(result.status, "failed");
  assert.equal(result.stop_reason, "error");
  assert.equal(result.model_calls, 1);
  assert.equal(result.tool_calls, 0);
  assert.match(String(result.error), /provider exploded/);

  const end = await client.waitForNotifications("run-model-error", "message_end");
  assert.equal(end.has_error, true);
  assert.equal(end.text_length, 0);
  for (const event of client.eventsFor("run-model-error")) assertNoRawPayload(event);
});

test("length finish_reason is preserved and does not run tools", async (t) => {
  const client = new WorkerClient();
  t.after(async () => {
    await client.close();
  });
  await client.initialize();

  client.modelHandler = () => completion({ text: "cut off", finish_reason: "length" });
  const result = asRecord(await client.run(runParams("run-length", [{ role: "user", content: "go" }])));
  assert.equal(result.status, "completed");
  assert.equal(result.stop_reason, "length");
  assert.equal(result.model_calls, 1);
  assert.equal(result.tool_calls, 0);
});

test("agent.continue works with initial toolResult history", async (t) => {
  const client = new WorkerClient();
  t.after(async () => {
    await client.close();
  });
  await client.initialize();

  client.modelHandler = () => completion({ text: "resumed" });
  const messages = [
    { role: "system", content: "continue from a prior tool result" },
    { role: "user", content: "original request" },
    {
      role: "assistant",
      content: [{ type: "toolCall", id: "call-history", name: "lookup", arguments: { key: "x" } }],
    },
    {
      role: "toolResult",
      toolCallId: "call-history",
      toolName: "lookup",
      content: [{ type: "text", text: "stored result" }],
      isError: false,
    },
  ];
  const result = asRecord(await client.run(runParams("run-resume", messages)));

  assert.equal(result.status, "completed");
  assert.equal(result.model_calls, 1);
  const request = client.modelRequests[0];
  assert.ok(request);
  const toolResult = request.messages.find((message) => message.role === "toolResult");
  assert.ok(toolResult);
  assert.equal(toolResult.toolCallId, "call-history");
  assert.equal(asRecord(asArray(toolResult.content)[0]).text, "stored result");
});

test("model.complete JSON-RPC failure and malformed completion become failed runs", async (t) => {
  const client = new WorkerClient();
  t.after(async () => {
    await client.close();
  });
  await client.initialize();

  client.modelHandler = () => {
    throw new RpcRemoteError(-32050, "provider transport failed");
  };
  const transportFailure = asRecord(
    await client.run(runParams("run-rpc-error", [{ role: "user", content: "go" }])),
  );
  assert.equal(transportFailure.status, "failed");
  assert.equal(transportFailure.stop_reason, "error");
  assert.match(String(transportFailure.error), /provider transport failed/);

  client.modelHandler = () => ({ text: 42, finish_reason: "stop" });
  const malformed = asRecord(
    await client.run(runParams("run-malformed-completion", [{ role: "user", content: "go" }])),
  );
  assert.equal(malformed.status, "failed");
  assert.equal(malformed.stop_reason, "error");
  assert.match(String(malformed.error), /text must be a string/);
});
