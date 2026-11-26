// What's waiting for approval, per agent, from the one approvals list the app reads.
// A list that failed to load (null) counts as nothing waiting: the page says nothing about it.

import type { ApprovalItem } from "./api";

export function waitingByAgent(items: ApprovalItem[] | null): Map<string, number> {
  const counts = new Map<string, number>();
  for (const item of items ?? []) counts.set(item.agent_id, (counts.get(item.agent_id) ?? 0) + 1);
  return counts;
}

export function summaryText(published: number, waiting: number | null): string {
  if (published === 0) return "No agents yet";
  const base = `${published} published`;
  return waiting ? `${base}, ${waiting} waiting for approval` : base;
}
