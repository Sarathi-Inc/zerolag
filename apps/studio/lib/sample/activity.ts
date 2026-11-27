import type { Run } from "../data/types";
import { ago } from "./time";

export const SAMPLE_ACTIVITY: Record<string, Run[]> = {
  "customer-support-agent": [
    { id: "run-1", kind: "run", title: "Conversation: return policy", detail: "Answered with 1 citation.", at: ago(8), durationMs: 1200, status: "completed", retries: 0 },
    { id: "run-2", kind: "tool", title: "Shopify: look up order #1042", detail: "Order found, shipped.", at: ago(35), durationMs: 640, status: "completed", retries: 0 },
    { id: "run-3", kind: "error", title: "Custom API: order lookup", detail: "Timed out after 10 s. Retried once.", at: ago(90), durationMs: 10000, status: "failed", retries: 1 },
    { id: "run-4", kind: "schedule", title: "Morning backlog check", detail: "Reviewed 14 open tickets.", at: ago(60 * 10), durationMs: 8400, status: "completed", retries: 0 },
    { id: "run-5", kind: "run", title: "Conversation: escalation", detail: "Handed over to a human.", at: ago(60 * 12), durationMs: 2100, status: "completed", retries: 0 },
  ],
  "lead-qualifier": [
    { id: "run-6", kind: "error", title: "Check: lead scoring examples", detail: "2 of 5 checks failed.", at: ago(60 * 5), durationMs: 5300, status: "failed", retries: 0 },
  ],
};
