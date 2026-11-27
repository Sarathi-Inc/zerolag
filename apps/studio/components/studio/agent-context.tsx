"use client";

import { createContext, useContext } from "react";
import type { Agent } from "@/lib/data";

const AgentContext = createContext<Agent | null>(null);

export const AgentProvider = AgentContext.Provider;

/** The agent of the current /agents/[id] route; only valid under the agent layout. */
export function useAgent(): Agent {
  const agent = useContext(AgentContext);
  if (!agent) throw new Error("useAgent must be used inside the agent layout");
  return agent;
}
