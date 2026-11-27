"use client";

import { createContext, useContext } from "react";
import type { Agent } from "@/lib/data";

interface AgentContextValue {
  agent: Agent;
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
