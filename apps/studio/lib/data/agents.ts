import { api } from "../api";
import { SAMPLE_AGENTS } from "../sample/agents";
import { useStudio } from "../store";
import { clone, delay } from "./delay";
import { listSources } from "./knowledge";
import { listTools } from "./tools";
import { listSkills } from "./skills";
import { listSchedules } from "./schedules";
import { listMemory } from "./memory";
import { getBrowserSettings } from "./browser";
import type { Agent, AgentStatus, ProjectSummary, Status } from "./types";

/** The person's agents (their projects), newest first. Agents list and Home show these. */
export async function listProjects(): Promise<ProjectSummary[]> {
  return api<ProjectSummary[]>("/api/projects");
}

// Sample agents below back the agent detail pages until Plans 3-5; no list links to them.

export function allAgents(): Agent[] {
  const { agents, agentStatus } = useStudio.getState();
  return [...agents, ...SAMPLE_AGENTS].map((a) => (agentStatus[a.id] ? { ...a, status: agentStatus[a.id] } : a));
}

/** Capability counts and states are derived from what the agent actually has, so every screen agrees. */
async function withCapabilities(a: Agent): Promise<Agent> {
  const [sources, tools, skills, schedules, memory, browser] = await Promise.all([
    listSources(a.id),
    listTools(a.id),
    listSkills(a.id),
    listSchedules(a.id),
    listMemory(a.id),
    getBrowserSettings(a.id),
  ]);
  const has = (list: { status: Status }[], ...s: Status[]) => list.some((x) => s.includes(x.status));
  const knowledge: Status = !sources.length
    ? "draft"
    : has(sources, "failed", "needs_attention")
      ? "needs_attention"
      : has(sources, "processing", "syncing")
        ? "processing"
        : "connected";
  return {
    ...a,
    capabilities: {
      knowledge: { count: sources.length, state: knowledge },
      tools: { count: tools.length, state: !tools.length ? "draft" : has(tools, "needs_attention", "failed") ? "needs_attention" : "connected" },
      browser: { count: 0, state: browser.enabled ? "enabled" : "draft" },
      skills: { count: skills.length, state: !skills.length ? "draft" : skills.some((k) => k.enabled) ? "enabled" : "paused" },
      memory: { count: memory.length, state: memory.length ? "enabled" : "draft" },
      schedule: { count: schedules.length, state: !schedules.length ? "draft" : has(schedules, "active") ? "active" : "paused" },
    },
  };
}

export async function listAgents(): Promise<Agent[]> {
  await delay();
  return clone(await Promise.all(allAgents().map(withCapabilities)));
}

export async function getAgent(id: string): Promise<Agent | null> {
  await delay();
  const a = allAgents().find((x) => x.id === id);
  return a ? clone(await withCapabilities(a)) : null;
}

export async function setAgentStatus(id: string, status: AgentStatus): Promise<void> {
  await delay();
  useStudio.getState().setAgentStatusOf(id, status);
}
