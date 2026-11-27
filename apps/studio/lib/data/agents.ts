import { api } from "../api";
import { SAMPLE_AGENTS } from "../sample/agents";
import { useStudio } from "../store";
import { clone, delay } from "./delay";
import type { Agent, AgentStatus, ProjectSummary } from "./types";

/**
 * The person's agents (their projects), newest first. Agents list and Home show
 * these. A project nobody has written in yet (e.g. left before the first
 * message was sent) is not an agent, so it isn't listed.
 */
export async function listProjects(): Promise<ProjectSummary[]> {
  const all = await api<ProjectSummary[]>("/api/projects");
  return all.filter((p) => p.messageCount > 0);
}

// Sample agents below back the agent detail pages until Plans 3-5; no list links to them.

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
