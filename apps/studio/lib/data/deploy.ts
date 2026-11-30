import { api } from "../api";
import { SAMPLE_DEPLOYMENTS } from "../sample/deploy";
import { SAMPLE_VERSIONS } from "../sample/versions";
import { useStudio } from "../store";
import { clone, delay } from "./delay";
import { setAgentStatus } from "./agents";
import type { Deployment, ProjectDeployment } from "./types";

const BASE = "http://localhost:8000/agents";

function current(agentId: string): Deployment | null {
  return useStudio.getState().deploymentsBy[agentId] ?? SAMPLE_DEPLOYMENTS[agentId] ?? null;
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
      { label: "Conversations", value: "—", delta: "", tone: "neutral" },
      { label: "Avg response time", value: "—", delta: "", tone: "neutral" },
      { label: "Error rate", value: "—", delta: "", tone: "neutral" },
    ],
  };
  useStudio.getState().setDeploymentOf(agentId, d);
  await setAgentStatus(agentId, "active");
  return clone(d);
}

/** Sample agents only: republishes the agent's current version. */
export async function updateDeployment(agentId: string): Promise<Deployment | null> {
  await delay();
  const d = current(agentId);
  if (!d) return null;
  const cur = (useStudio.getState().versionsBy[agentId] ?? SAMPLE_VERSIONS[agentId] ?? []).find((v) => v.current);
  const next = { ...clone(d), version: cur?.id ?? d.version, status: "live" as const, updatedAt: new Date().toISOString() };
  useStudio.getState().setDeploymentOf(agentId, next);
  return clone(next);
}

/** Sample agents only: points the deployment at the previous version. */
export async function rollbackDeployment(agentId: string): Promise<Deployment | null> {
  await delay();
  const d = current(agentId);
  if (!d) return null;
  const n = Number(d.version.replace(/^v/, ""));
  const next = { ...clone(d), version: `v${Math.max(1, n - 1)}`, updatedAt: new Date().toISOString() };
  useStudio.getState().setDeploymentOf(agentId, next);
  return clone(next);
}

// --- Real agents: the deploy API (services/zerolag/zerolag/runtime/deploy.py) ---------------

const projectPath = (id: string) => `/api/projects/${encodeURIComponent(id)}`;

export async function getProjectDeployment(id: string): Promise<ProjectDeployment> {
  return api<ProjectDeployment>(`${projectPath(id)}/deployment`);
}

/** Deploys (or redeploys) the latest ready build. `apiKey` is set only when a key was made. */
export async function deployProject(id: string, opts: { rotateKey?: boolean } = {}): Promise<ProjectDeployment> {
  return api<ProjectDeployment>(`${projectPath(id)}/deploy`, {
    method: "POST",
    body: opts.rotateKey ? { rotateKey: true } : {},
  });
}

/** Stops the agent: its address answers 404 and its key stops working. */
export async function undeployProject(id: string): Promise<ProjectDeployment> {
  return api<ProjectDeployment>(`${projectPath(id)}/undeploy`, { method: "POST", body: {} });
}

/** The latest ready build's files, as a zip download (same-origin, so the session applies). */
export const packageUrl = (id: string) => `${projectPath(id)}/package.zip`;

/** Makes a new webhook secret for a long-running agent, shown once. It redeploys the agent,
 *  so the deployment status is what to look at next. */
export async function rotateWebhookSecret(id: string): Promise<ProjectDeployment> {
  return api<ProjectDeployment>(`${projectPath(id)}/deployment/webhook-secret`, { method: "POST", body: {} });
}
