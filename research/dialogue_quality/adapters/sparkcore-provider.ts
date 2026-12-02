import { deepEqual, equal } from "node:assert/strict";
import { generateText } from "./lib/ai/client";

async function main() {
  process.env.GOOGLE_AI_STUDIO_API_KEY = "d11-offline-stub";
  process.env.LITELLM_BASE_URL = "http://127.0.0.1:9";
  const routes: string[] = [];
  const originalFetch = globalThis.fetch;
  globalThis.fetch = async (request) => {
    const address = String(request);
    routes.push(address);
    if (address !== "https://generativelanguage.googleapis.com/v1beta/models/gemini-2.5-flash:generateContent") {
      throw new Error("Unexpected route in the D11 offline provider test");
    }
    return Response.json({
      candidates: [{ content: { parts: [{ text: "D11 transport sentinel." }] } }],
    });
  };
  try {
    const result = await generateText({
      model: "deepseek-flash",
      messages: [{ role: "user", content: "D11 synthetic provider capability probe" }],
      maxOutputTokens: 32,
    });
    equal(result.content, "D11 transport sentinel.");
    equal(result.model, "gemini-2.5-flash");
    deepEqual(routes, [
      "https://generativelanguage.googleapis.com/v1beta/models/gemini-2.5-flash:generateContent",
    ]);
    console.log(JSON.stringify({
      suppliedModel: "deepseek-flash",
      actualModel: result.model,
      routes,
      transport: "stub",
    }));
  } finally {
    globalThis.fetch = originalFetch;
  }
}

void main();
