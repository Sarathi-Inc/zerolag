import { api } from "../api";
import { formatUsd } from "../money";
import type { UsageReport } from "./types";

/** Spend and calls over the last `days` UTC days (1–90), from the gateway's metering. */
export async function getUsageReport(days = 30): Promise<UsageReport> {
  return api<UsageReport>(`/api/usage?days=${days}`);
}

/** The same report, limited to one agent's calls. */
export async function getProjectUsage(id: string, days = 30): Promise<UsageReport> {
  return api<UsageReport>(`/api/projects/${encodeURIComponent(id)}/usage?days=${days}`);
}

/** Today's spend against the cap (GET /api/usage/today; amounts are decimal strings). */
export interface UsageToday {
  spent_usd: string;
  cap_usd: string;
  agent_spent_usd: string;
  agent_cap_usd: string;
  remaining_usd: string;
  resets_at: string;
  /** the monthly limit, or null for none */
  monthly_cap_usd?: string | null;
  month_spent_usd?: string;
  /** a full sentence (renewal time, who to ask) while spending is refused, else null */
  limit_message?: string | null;
}

export async function getUsageToday(): Promise<UsageToday> {
  return api<UsageToday>("/api/usage/today");
}

/** What deployed agents have used of their share of today's cap; null when the figures are
 *  hidden (a collaborator never sees the owner's account). */
export function agentShareLine(today: UsageReport["today"]): string | null {
  if (today.agentSpentUsd == null || today.agentCapUsd == null) return null;
  return `Deployed agents: ${formatUsd(today.agentSpentUsd)} of ${formatUsd(today.agentCapUsd)} today.`;
}
