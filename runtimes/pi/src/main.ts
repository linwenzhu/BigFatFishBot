import { JsonRpcPeer } from "./rpc.ts";
import { log } from "./log.ts";
import {
  PI_AGENT_CORE_VERSION,
  PI_AI_VERSION,
  REQUIRED_PI_VERSION,
  WORKER_VERSION,
  versionsMatchPin,
} from "./versions.ts";
import { PiWorker } from "./worker.ts";

if (!versionsMatchPin()) {
  log("error", "Pi SDK version pin mismatch", {
    required: REQUIRED_PI_VERSION,
    pi_agent_core: PI_AGENT_CORE_VERSION,
    pi_ai: PI_AI_VERSION,
  });
  process.exit(1);
}

const peer = new JsonRpcPeer(process.stdin, process.stdout);
const worker = new PiWorker(peer);
let closing = false;

function closeWorker(): void {
  if (closing) return;
  closing = true;
  worker.abortAll();
  peer.close();
  process.stdin.pause();
}

peer.setNotificationHandler(async (method, params) => {
  if (method === "agent.cancel") {
    try {
      await worker.handleRequest("agent.cancel", params);
    } catch (error) {
      log("debug", "agent.cancel notification had no effect", {
        kind: error instanceof Error ? error.name : typeof error,
      });
    }
    return;
  }
  if (method === "worker.shutdown") {
    await worker.handleRequest("worker.shutdown", params);
    setImmediate(closeWorker);
    return;
  }
  log("debug", "ignoring inbound notification", { method });
});

peer.setRequestHandler(async (method, params) => {
  const result = await worker.handleRequest(method, params);
  if (method === "worker.shutdown") {
    // Let the JSON-RPC response reach stdout before closing the transport.
    setImmediate(closeWorker);
  }
  return result;
});

process.stdin.on("end", () => {
  log("info", "stdin closed; stopping worker");
  closeWorker();
});
process.stdin.on("close", () => {
  closeWorker();
});

process.on("SIGINT", () => {
  log("info", "SIGINT; stopping worker");
  closeWorker();
});
process.on("SIGTERM", () => {
  log("info", "SIGTERM; stopping worker");
  closeWorker();
});
process.on("uncaughtException", (error: Error) => {
  log("error", "uncaught exception", { kind: error.name });
  process.exit(1);
});
process.on("unhandledRejection", (reason: unknown) => {
  log("error", "unhandled rejection", {
    kind: reason instanceof Error ? reason.name : typeof reason,
  });
  process.exit(1);
});

log("info", "pi worker listening", {
  version: WORKER_VERSION,
  pi_agent_core: PI_AGENT_CORE_VERSION,
  pi_ai: PI_AI_VERSION,
});
process.stdin.resume();
