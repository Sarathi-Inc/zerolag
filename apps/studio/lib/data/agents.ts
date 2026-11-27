import { SAMPLE_AGENTS } from "../sample/agents";
import { useStudio } from "../store";
import { clone, delay } from "./delay";
import type { Agent } from "./types";

export function allAgents(): Agent[] {
  return [...useStudio.getState().agents, ...SAMPLE_AGENTS];
}

export async function listAgents(): Promise<Agent[]> {
  await delay();
  return clone(allAgents());
}

export async function getAgent(id: string): Promise<Agent | null> {
  await delay();
  const a = allAgents().find((x) => x.id === id);
  return a ? clone(a) : null;
}
