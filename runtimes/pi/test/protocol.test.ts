import test from "node:test";
import assert from "node:assert/strict";
import { WorkerClient, asRecord } from "./helpers/harness.ts";

test("worker starts without provider credentials and answers health", async (t) => {
  const client = new WorkerClient();
  t.after(async () => {
    await client.close();
  });
  const health = asRecord(await client.health());
  assert.equal(health.status, "ok");
  assert.equal(health.active_runs, 0);
  assert.equal(health.pi_agent_core_version, "1.8.0");
  assert.equal(health.pi_ai_version, "1.8.0");
  await client.assertNoNonJsonStdout();
});

test("unknown methods and invalid params use JSON-RPC error codes", async (t) => {
  const client = new WorkerClient();
  t.after(async () => {
    await client.close();
  });
  await client.initialize();

  await assert.rejects(
    () => client.request("no.such.method", {}),
    (error: unknown) => (error as { code?: number }).code === -32601,
  );
  await assert.rejects(
    () => client.request("agent.run", {}),
    (error: unknown) => (error as { code?: number }).code === -32602,
  );
  await assert.rejects(
    () => client.request("agent.run", { run_id: "run-bad", messages: [{ role: "assistant", content: [] }] }),
    (error: unknown) => (error as { code?: number }).code === -32602,
  );
});

test("duplicate active run_id is rejected, and shutdown is clean", async (t) => {
  const client = new WorkerClient();
  t.after(async () => {
    await client.close();
  });
  await client.initialize();

  client.modelHandler = () => new Promise(() => {});
  const firstRun = client.run({
    run_id: "run-duplicate",
    messages: [{ role: "user", content: "hold" }],
    tools: [],
    limits: { max_model_calls: 4, max_tool_calls: 4, timeout_ms: 5000 },
  });
  await client.waitForModelRequests("run-duplicate");

  await assert.rejects(
    () =>
      client.run({
        run_id: "run-duplicate",
        messages: [{ role: "user", content: "hold" }],
        tools: [],
        limits: { max_model_calls: 4, max_tool_calls: 4, timeout_ms: 5000 },
      }),
    (error: unknown) => (error as { code?: number }).code === -32001,
  );

  await client.cancel("run-duplicate");
  const result = asRecord(await firstRun);
  assert.equal(result.status, "cancelled");
  await client.assertNoNonJsonStdout();
});
