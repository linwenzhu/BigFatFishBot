import test from "node:test";
import assert from "node:assert/strict";
import { WorkerClient, asRecord, completion, toolCall } from "./helpers/harness.ts";

function delay(ms: number): Promise<void> {
  return new Promise((resolve) => {
    setTimeout(resolve, ms);
  });
}

test("concurrent agent.run requests keep independent state and interleave", async (t) => {
  const client = new WorkerClient();
  t.after(async () => {
    await client.close();
  });
  await client.initialize();

  let release: () => void = () => {};
  const gate = new Promise<void>((resolve) => {
    release = resolve;
  });
  const modelCalls = new Map<string, number>();

  client.modelHandler = async (params) => {
    await gate;
    const count = (modelCalls.get(params.run_id) ?? 0) + 1;
    modelCalls.set(params.run_id, count);
    if (params.run_id === "run-a" && count === 1) {
      await delay(20);
      return completion({ tool_calls: [toolCall("call-a", "slow_tool", { run: "a" })] });
    }
    await delay(40);
    return completion({ text: `${params.run_id} done` });
  };
  client.toolHandler = async (params) => {
    await delay(25);
    return { content: `${params.run_id}:${params.name}` };
  };

  const tools = [
    {
      name: "slow_tool",
      label: "Slow",
      description: "slow tool",
      parameters: { type: "object", properties: { run: { type: "string" } } },
    },
  ];
  const base = (runId: string) => ({
    run_id: runId,
    messages: [{ role: "user", content: runId }],
    tools,
    limits: { max_model_calls: 4, max_tool_calls: 4, timeout_ms: 5000 },
    max_tokens: 256,
  });

  const promiseA = client.run(base("run-a"));
  const promiseB = client.run(base("run-b"));

  await client.waitForModelRequests("run-a", 1);
  await client.waitForModelRequests("run-b", 1);
  const health = asRecord(await client.health());
  assert.equal(health.active_runs, 2);

  release();
  const [resultA, resultB] = await Promise.all([promiseA, promiseB]);

  assert.equal(asRecord(resultA).status, "completed");
  assert.equal(asRecord(resultA).stop_reason, "stop");
  assert.equal(asRecord(resultA).model_calls, 2);
  assert.equal(asRecord(resultA).tool_calls, 1);

  assert.equal(asRecord(resultB).status, "completed");
  assert.equal(asRecord(resultB).stop_reason, "stop");
  assert.equal(asRecord(resultB).model_calls, 1);
  assert.equal(asRecord(resultB).tool_calls, 0);

  assert.equal(client.toolRequests.length, 1);
  assert.equal(client.toolRequests[0]?.run_id, "run-a");

  const eventsA = client.eventsFor("run-a");
  const eventsB = client.eventsFor("run-b");
  assert.ok(eventsA.every((event) => event.run_id === "run-a"));
  assert.ok(eventsB.every((event) => event.run_id === "run-b"));
  assert.ok(eventsA.some((event) => event.type === "agent_end"));
  assert.ok(eventsB.some((event) => event.type === "agent_end"));
  assert.deepEqual(
    eventsA.map((event) => event.seq),
    eventsA.map((_, index) => index + 1),
  );
  assert.deepEqual(
    eventsB.map((event) => event.seq),
    eventsB.map((_, index) => index + 1),
  );
});
