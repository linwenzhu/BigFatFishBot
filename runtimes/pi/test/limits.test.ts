import test from "node:test";
import assert from "node:assert/strict";
import { WorkerClient, asRecord, completion, toolCall } from "./helpers/harness.ts";
import type { JsonRecord } from "./helpers/harness.ts";

function runParams(runId: string, limits: JsonRecord, tools: unknown[] = []): JsonRecord {
  return {
    run_id: runId,
    messages: [{ role: "user", content: "go" }],
    tools,
    limits,
    max_tokens: 256,
  };
}

const echoTool = {
  name: "echo",
  label: "Echo",
  description: "echo",
  parameters: { type: "object", properties: { n: { type: "number" } } },
};

test("timeout aborts a pending model call", async (t) => {
  const client = new WorkerClient();
  t.after(async () => {
    await client.close();
  });
  await client.initialize();

  client.modelHandler = () => new Promise(() => {});
  const result = asRecord(
    await client.run(runParams("run-timeout", { max_model_calls: 4, max_tool_calls: 4, timeout_ms: 120 })),
  );

  assert.equal(result.status, "timeout");
  assert.equal(result.stop_reason, "aborted");
  assert.equal(result.model_calls, 1);
  assert.equal(result.tool_calls, 0);
  assert.match(String(result.error), /timeout after 120ms/);
});

test("agent.cancel aborts an active run and returns the final cancelled result", async (t) => {
  const client = new WorkerClient();
  t.after(async () => {
    await client.close();
  });
  await client.initialize();

  client.modelHandler = () => new Promise(() => {});
  const runPromise = client.run(
    runParams("run-cancel", { max_model_calls: 4, max_tool_calls: 4, timeout_ms: 5000 }),
    5000,
  );
  await client.waitForModelRequests("run-cancel");

  const cancelled = asRecord(await client.cancel("run-cancel"));
  assert.equal(cancelled.cancelled, true);
  assert.equal(cancelled.run_id, "run-cancel");

  const result = asRecord(await runPromise);
  assert.equal(result.status, "cancelled");
  assert.equal(result.stop_reason, "aborted");
  assert.match(String(result.error), /cancelled by client/);

  await assert.rejects(
    () => client.cancel("missing-run"),
    (error: unknown) => (error as { code?: number }).code === -32002,
  );
});

test("max_model_calls stops the loop without issuing an extra model RPC", async (t) => {
  const client = new WorkerClient();
  t.after(async () => {
    await client.close();
  });
  await client.initialize();

  let index = 0;
  client.modelHandler = () => {
    index += 1;
    return completion({ tool_calls: [toolCall(`call-${index}`, "echo", { n: index })] });
  };
  client.toolHandler = () => ({ content: "ok" });

  const result = asRecord(
    await client.run(
      runParams("run-max-models", { max_model_calls: 2, max_tool_calls: 10, timeout_ms: 5000 }, [echoTool]),
    ),
  );

  assert.equal(result.status, "failed");
  assert.equal(result.stop_reason, "error");
  assert.equal(result.model_calls, 2);
  assert.equal(result.tool_calls, 2);
  assert.match(String(result.error), /model call limit exceeded \(max_model_calls=2\)/);
  assert.equal(client.modelRequests.length, 2);
  assert.equal(client.toolRequests.length, 2);
});

test("max_tool_calls denies the extra tool and fails the run", async (t) => {
  const client = new WorkerClient();
  t.after(async () => {
    await client.close();
  });
  await client.initialize();

  let index = 0;
  client.modelHandler = () => {
    index += 1;
    return completion({ tool_calls: [toolCall(`call-${index}`, "echo", { n: index })] });
  };
  client.toolHandler = () => ({ content: "ok" });

  const result = asRecord(
    await client.run(
      runParams("run-max-tools", { max_model_calls: 10, max_tool_calls: 1, timeout_ms: 5000 }, [echoTool]),
    ),
  );

  assert.equal(result.status, "failed");
  assert.equal(result.tool_calls, 1);
  assert.match(String(result.error), /tool call limit exceeded \(max_tool_calls=1\)/);
  assert.equal(client.toolRequests.length, 1);

  const deniedEnd = await client.waitForNotifications("run-max-tools", "tool_execution_end", 2);
  assert.equal(deniedEnd.is_error, true);
});

test("max_tool_calls=0 denies every tool", async (t) => {
  const client = new WorkerClient();
  t.after(async () => {
    await client.close();
  });
  await client.initialize();

  client.modelHandler = () => completion({ tool_calls: [toolCall("call-0", "echo", { n: 0 })] });
  client.toolHandler = () => ({ content: "should not run" });

  const result = asRecord(
    await client.run(
      runParams("run-zero-tools", { max_model_calls: 5, max_tool_calls: 0, timeout_ms: 5000 }, [echoTool]),
    ),
  );

  assert.equal(result.status, "failed");
  assert.equal(result.tool_calls, 0);
  assert.match(String(result.error), /tool call limit exceeded/);
  assert.equal(client.toolRequests.length, 0);
});

test("timeout aborts a pending tool execution", async (t) => {
  const client = new WorkerClient();
  t.after(async () => {
    await client.close();
  });
  await client.initialize();

  let modelCalls = 0;
  client.modelHandler = () => {
    modelCalls += 1;
    if (modelCalls === 1) return completion({ tool_calls: [toolCall("call-slow", "echo", { n: 1 })] });
    return completion({ text: "unreachable" });
  };
  client.toolHandler = () => new Promise(() => {});

  const result = asRecord(
    await client.run(
      runParams("run-tool-timeout", { max_model_calls: 4, max_tool_calls: 4, timeout_ms: 120 }, [echoTool]),
    ),
  );
  assert.equal(result.status, "timeout");
  assert.equal(result.stop_reason, "aborted");
  assert.equal(result.tool_calls, 1);
  assert.match(String(result.error), /timeout after 120ms/);
  const end = await client.waitForNotifications("run-tool-timeout", "tool_execution_end");
  assert.equal(end.is_error, true);
});

test("agent.cancel notification (Python bridge form) cancels an active run", async (t) => {
  const client = new WorkerClient();
  t.after(async () => {
    await client.close();
  });
  await client.initialize();

  client.modelHandler = () => new Promise(() => {});
  const runPromise = client.run(
    runParams("run-cancel-notify", { max_model_calls: 4, max_tool_calls: 4, timeout_ms: 5000 }),
    5000,
  );
  await client.waitForModelRequests("run-cancel-notify");
  client.notify("agent.cancel", { run_id: "run-cancel-notify" });

  const result = asRecord(await runPromise);
  assert.equal(result.status, "cancelled");
  assert.equal(result.stop_reason, "aborted");
  assert.match(String(result.error), /cancelled by client/);
});
