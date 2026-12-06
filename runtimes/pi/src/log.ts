type Level = "silent" | "error" | "warn" | "info" | "debug";

const ORDER: Record<Level, number> = {
  silent: 0,
  error: 1,
  warn: 2,
  info: 3,
  debug: 4,
};

function configuredLevel(): Level {
  const raw = (process.env.PI_WORKER_LOG_LEVEL ?? "info").toLowerCase();
  return raw in ORDER ? (raw as Level) : "info";
}

const threshold = ORDER[configuredLevel()];

/**
 * Diagnostics go to stderr only. Callers must never pass message text, tool
 * arguments, tool output, credentials, or full model responses to this function.
 */
export function log(level: Exclude<Level, "silent">, message: string, fields?: Record<string, unknown>): void {
  if (ORDER[level] > threshold) return;
  let line = `[pi-worker] ${level}: ${message}`;
  if (fields !== undefined) {
    for (const [key, value] of Object.entries(fields)) {
      if (value === undefined) continue;
      if (typeof value === "string" || typeof value === "number" || typeof value === "boolean") {
        line += ` ${key}=${String(value)}`;
      } else {
        line += ` ${key}=${JSON.stringify(value)}`;
      }
    }
  }
  process.stderr.write(`${line}\n`);
}
