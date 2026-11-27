import { FALLBACK_REPLY, RETURN_POLICY_REPLY } from "../sample/test-replies";
import { clone, delay } from "./delay";
import type { TestReply } from "./types";

/** Scripted reply for the testing playground; "return" questions get the board's answer. */
export async function sendTestMessage(_agentId: string, text: string): Promise<TestReply> {
  await delay();
  return clone(/return|refund/i.test(text) ? RETURN_POLICY_REPLY : FALLBACK_REPLY);
}
