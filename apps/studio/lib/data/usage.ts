import { api } from "../api";
import { formatUsd } from "../money";
import type { Notification, UsageReport } from "./types";

/** Spend and calls over the last `days` UTC days (1–90), from the gateway's metering. */
export async function getUsageReport(days = 30): Promise<UsageReport> {
  return api<UsageReport>(`/api/usage?days=${days}`);
}

/** The same report, limited to one agent's calls. */
export async function getProjectUsage(id: string, days = 30): Promise<UsageReport> {
  return api<UsageReport>(`/api/projects/${encodeURIComponent(id)}/usage?days=${days}`);
}

/** Level 1 sends no notifications yet: the bell is honest and empty. */
export async function listNotifications(): Promise<Notification[]> {
  return [];
}

/** Today's spend against the cap (GET /api/usage/today; amounts are decimal strings). */
export interface UsageToday {
  spent_usd: string;
  cap_usd: string;
  agent_spent_usd: string;
  agent_cap_usd: string;
  remaining_usd: string;
  resets_at: string;
}

export async function getUsageToday(): Promise<UsageToday> {
  return api<UsageToday>("/api/usage/today");
}

/** What deployed agents have used of their share of today's cap. */
export function agentShareLine(today: UsageReport["today"]): string {
  return `Deployed agents: ${formatUsd(today.agentSpentUsd)} of ${formatUsd(today.agentCapUsd)} today.`;
}
