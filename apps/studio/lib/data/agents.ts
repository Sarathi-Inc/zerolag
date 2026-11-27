import { SAMPLE_AGENTS } from "../sample/agents";
import { useStudio } from "../store";
import { clone, delay } from "./delay";
import type { Agent, AgentStatus } from "./types";

export function allAgents(): Agent[] {
  const { agents, agentStatus } = useStudio.getState();
  return [...agents, ...SAMPLE_AGENTS].map((a) => (agentStatus[a.id] ? { ...a, status: agentStatus[a.id] } : a));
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

export async function setAgentStatus(id: string, status: AgentStatus): Promise<void> {
  await delay();
  useStudio.getState().setAgentStatusOf(id, status);
}
