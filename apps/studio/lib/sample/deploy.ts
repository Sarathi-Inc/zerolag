import type { Deployment } from "../data/types";
import { ago } from "./time";

const BASE = "http://localhost:8000/agents";

function deployment(agentId: string, status: "live" | "paused", version: string, updated: number): Deployment {
  return {
    agentId,
    status,
    version,
    updatedAt: ago(updated),
    endpoints: {
      api: `${BASE}/${agentId}/v1/runs`,
      mcp: `${BASE}/${agentId}/mcp`,
      a2a: `${BASE}/${agentId}/.well-known/agent-card.json`,
    },
    metrics: [
      { label: "Conversations", value: "12.4K", delta: "+24%", tone: "good" },
      { label: "Avg response time", value: "1.2s", delta: "−18%", tone: "good" },
      { label: "Error rate", value: "0.8%", delta: "−0.3 pt", tone: "good" },
    ],
  };
}

export const SAMPLE_DEPLOYMENTS: Record<string, Deployment> = {
  "customer-support-agent": deployment("customer-support-agent", "live", "v3", 125),
  "daily-report-bot": deployment("daily-report-bot", "paused", "v1", 60 * 24 * 3),
};
