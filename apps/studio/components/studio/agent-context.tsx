"use client";

import { createContext, useContext } from "react";
import { isCollaborator, type Agent, type ProjectAgent } from "@/lib/data";
import type { EmployeeSummary } from "@/lib/employees";

interface AgentContextValue {
  agent: Agent;
  /** set for a real project (built by Zerolag); null for a sample agent */
  project: ProjectAgent | null;
  /** set when the project is an AI employee (its workspace differs: chat first, no Deploy) */
  employee?: EmployeeSummary | null;
  /** Re-reads the agent, e.g. after a change that affects the header status. */
  refresh: () => Promise<void>;
}

const AgentContext = createContext<AgentContextValue | null>(null);

export const AgentProvider = AgentContext.Provider;

function useValue(): AgentContextValue {
  const v = useContext(AgentContext);
  if (!v) throw new Error("useAgent must be used inside the agent layout");
  return v;
}

/** The agent of the current /agents/[id] route; only valid under the agent layout. */
export const useAgent = (): Agent => useValue().agent;

/** Re-reads the agent so the header and tabs show its latest status. */
export const useRefreshAgent = (): (() => Promise<void>) => useValue().refresh;

/** The real project behind this agent page, or null for a sample agent. */
export const useProject = (): ProjectAgent | null => useValue().project;

/** Whether the reader is a collaborator on this agent (owner-only controls are hidden). */
export const useIsCollaborator = (): boolean => isCollaborator(useValue().project?.draft);

/** The AI employee behind this agent page, or null for any other agent. */
export const useEmployee = (): EmployeeSummary | null => useValue().employee ?? null;
