import { SAMPLE_ACTIVITY } from "../sample/activity";
import { clone, delay } from "./delay";
import type { Run } from "./types";

export async function listActivity(agentId: string): Promise<Run[]> {
  await delay();
  return clone(SAMPLE_ACTIVITY[agentId] ?? []);
}
