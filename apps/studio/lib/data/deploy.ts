import { SAMPLE_DEPLOYMENTS } from "../sample/deploy";
import { clone, delay } from "./delay";
import { setAgentStatus } from "./agents";
import type { Deployment } from "./types";

const BASE = "http://localhost:8000/agents";

/** Deployments created or changed this session; sample records sit underneath. */
const session = new Map<string, Deployment>();

function current(agentId: string): Deployment | null {
  return session.get(agentId) ?? SAMPLE_DEPLOYMENTS[agentId] ?? null;
}

/** null when the agent has not been deployed. */
export async function getDeployment(agentId: string): Promise<Deployment | null> {
  await delay();
  const d = current(agentId);
  return d ? clone(d) : null;
}

/** First deployment of an agent: publishes its endpoints and marks the agent Active. */
export async function deployAgent(agentId: string): Promise<Deployment> {
  await delay();
  const d: Deployment = {
    agentId,
    status: "live",
    version: "v1",
    updatedAt: new Date().toISOString(),
    endpoints: {
      api: `${BASE}/${agentId}/v1/runs`,
      mcp: `${BASE}/${agentId}/mcp`,
      a2a: `${BASE}/${agentId}/.well-known/agent-card.json`,
    },
    metrics: [
      { label: "Conversations", value: "0", delta: "+0%", tone: "neutral" },
      { label: "Avg response time", value: "—", delta: "−0%", tone: "neutral" },
      { label: "Error rate", value: "0%", delta: "−0 pt", tone: "neutral" },
    ],
  };
  session.set(agentId, d);
  await setAgentStatus(agentId, "active");
  return clone(d);
}

/** Prototype action: republishes the current version. */
export async function updateDeployment(agentId: string): Promise<Deployment | null> {
  await delay();
  const d = current(agentId);
  if (!d) return null;
  const next = { ...clone(d), status: "live" as const, updatedAt: new Date().toISOString() };
  session.set(agentId, next);
  return clone(next);
}

/** Prototype action: points the deployment at the previous version. */
export async function rollbackDeployment(agentId: string): Promise<Deployment | null> {
  await delay();
  const d = current(agentId);
  if (!d) return null;
  const n = Number(d.version.replace(/^v/, ""));
  const next = { ...clone(d), version: `v${Math.max(1, n - 1)}`, updatedAt: new Date().toISOString() };
  session.set(agentId, next);
  return clone(next);
}
