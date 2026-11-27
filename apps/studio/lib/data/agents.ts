import { api, ApiError } from "../api";
import { getDraft } from "./creation";
import { SAMPLE_AGENTS } from "../sample/agents";
import { useStudio } from "../store";
import { clone, delay } from "./delay";
import type { Agent, AgentStatus, Build, Draft, ProjectSummary } from "./types";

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

// --- Real agents: a project whose plan is approved ----------------------------------------

/** Real projects have server ids (`prj_…`); anything else under /agents/[id] is a sample agent. */
export const isProjectId = (id: string) => id.startsWith("prj_");

export interface ProjectAgent {
  draft: Draft;
  build: Build | null;
}

/** A real project for its agent pages; null when it doesn't exist or isn't the reader's. */
export async function getProjectAgent(id: string): Promise<ProjectAgent | null> {
  try {
    const draft = await getDraft(id);
    return { draft, build: draft.build };
  } catch (e) {
    if (e instanceof ApiError && e.status === 404) return null;
    throw e;
  }
}

const PROJECT_AGENT_STATUS: Record<Draft["status"], AgentStatus> = {
  conversing: "draft",
  prd: "draft",
  approved: "draft",
  building: "draft",
  ready: "active",
  build_failed: "needs_attention",
};

/** The project as the shared agent shape (header, tabs). */
export function agentFromProject({ draft }: ProjectAgent): Agent {
  return {
    id: draft.id,
    name: draft.prd?.name ?? draft.title,
    description: draft.prd?.job ?? draft.prompt,
    status: PROJECT_AGENT_STATUS[draft.status],
    template: draft.prd?.template ?? "chat",
    model: draft.prd?.modelTier.modelId ?? "",
    updatedAt: draft.updatedAt,
  };
}
