import { readFileSync } from "node:fs";
import { buildAnswerCompositionSpec } from "./lib/chat/answer-composition-spec";
import { buildHumanizedDeliveryPacket } from "./lib/chat/humanized-delivery-packet";
import { buildHumanizedDeliveryPromptSection } from "./lib/chat/humanized-delivery-prompt";
import { hashString } from "./lib/chat/runtime-core-helpers";

type Case = { id: string; user: string; history: [string, string][] };
const cases: Case[] = JSON.parse(readFileSync(process.argv[2], "utf-8"));
if (cases.length !== 12 || cases.some((c) => !/^d11-s\d{2}$/.test(c.id))) {
  throw new Error("Use the D11 synthetic screening fixture");
}

for (const test of cases) {
  const time = new Date().toISOString();
  const turns = test.history.flatMap(([user, assistant], i) => [
    { message_id: `user-${i}`, role: "user" as const, content: user, created_at: time },
    { message_id: `assistant-${i}`, role: "assistant" as const, content: assistant, created_at: time },
  ]);
  turns.push({ message_id: "current", role: "user", content: test.user, created_at: time });
  const spec = buildAnswerCompositionSpec({
    runtimeSurface: "im_summary",
    replyLanguage: "zh-Hans",
    latestUserMessage: test.user,
    temporalContext: {
      timezone: "UTC",
      localDate: time.slice(0, 10),
      localTime: time.slice(11, 16),
      partOfDay: "evening",
    },
    temporalHints: {
      recentSameSession: test.history.length > 0,
      sameDayContinuation: test.history.length > 0,
      consecutiveUserMessages: 1,
      minutesSinceLastAssistant: 2,
    },
    recentRawTurns: turns,
    answer: {
      questionType: "other",
      strategy: "default-grounded",
      carryoverPolicy: "allowed",
      forbiddenMoves: [],
      sceneGoal: "answer_grounded_default",
    },
  });
  const packet = buildHumanizedDeliveryPacket({
    spec,
    hashString,
    // Keep SparkCore's application-feedback write/lookup path out of this component test.
    detectNegativeProductFeedbackSignal: () => ({ detected: false, category: null }),
  });
  const section = buildHumanizedDeliveryPromptSection({ packet, replyLanguage: "zh-Hans" });
  console.log(JSON.stringify({
    id: test.id,
    userState: packet.userState,
    strategy: packet.deliveryStrategy,
    promptSection: section,
  }));
}
