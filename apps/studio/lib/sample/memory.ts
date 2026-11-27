import type { MemoryEntry, MemoryPolicy } from "../data/types";
import { ago } from "./time";

export const SAMPLE_MEMORY: Record<string, MemoryEntry[]> = {
  "customer-support-agent": [
    { id: "mem-1", scope: "user", kind: "persistent", text: "Prefers email over phone for follow-ups.", createdAt: ago(60 * 48) },
    { id: "mem-2", scope: "user", kind: "conversation", text: "Asked about the return window for order #1042.", createdAt: ago(30) },
    { id: "mem-3", scope: "agent", kind: "persistent", text: "Refunds over $200 go to a human for approval.", createdAt: ago(60 * 24 * 6) },
  ],
};
export const SAMPLE_MEMORY_POLICY: MemoryPolicy = {
  scope: "Persistent, per user and per agent",
  retentionDays: 90,
};
