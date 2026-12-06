import { readFileSync } from "node:fs";
import { fileURLToPath } from "node:url";

function installedVersion(specifier: string): string {
  try {
    const resolved = import.meta.resolve(specifier);
    const packageJsonPath = fileURLToPath(new URL("../package.json", resolved));
    const parsed: unknown = JSON.parse(readFileSync(packageJsonPath, "utf8"));
    if (typeof parsed === "object" && parsed !== null && "version" in parsed) {
      const version = (parsed as { version?: unknown }).version;
      if (typeof version === "string") return version;
    }
    return "unknown";
  } catch {
    return "unknown";
  }
}

export const PI_AGENT_CORE_VERSION = installedVersion("@earendil-works/pi-agent-core");
export const PI_AI_VERSION = installedVersion("@earendil-works/pi-ai");
export const REQUIRED_PI_VERSION = "1.8.0";
export const WORKER_VERSION = "0.1.0";
export const PROTOCOL_VERSION = "1.0";

export function versionsMatchPin(): boolean {
  return PI_AGENT_CORE_VERSION === REQUIRED_PI_VERSION && PI_AI_VERSION === REQUIRED_PI_VERSION;
}
