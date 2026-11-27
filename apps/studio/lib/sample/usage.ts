import type { Model, ModelToken, Notification, UsageBreakdown, UsageSummary } from "../data/types";
import { ago } from "./time";

function nextUtcMidnight(): string {
  const d = new Date();
  d.setUTCHours(24, 0, 0, 0);
  return d.toISOString();
}

export const sampleUsage = (): UsageSummary => ({
  spent_usd: "0.420000",
  cap_usd: "5.00",
  remaining_usd: "4.580000",
  resets_at: nextUtcMidnight(),
});

export const sampleBreakdown = (): UsageBreakdown => {
  const spend = [0.31, 0.55, 0.28, 0.72, 0.64, 0.38, 0.42];
  return {
    daily: spend.map((spent_usd, n) => ({
      date: new Date(Date.now() - (6 - n) * 86_400_000).toISOString().slice(0, 10),
      spent_usd,
    })),
    byModel: [
      { label: "Claude Sonnet", spent_usd: 0.31 },
      { label: "Claude Haiku", spent_usd: 0.11 },
    ],
    byAgent: [
      { label: "Customer Support Agent", spent_usd: 0.29 },
      { label: "Lead Qualifier", spent_usd: 0.08 },
      { label: "Daily Report Bot", spent_usd: 0.05 },
    ],
  };
};

export const SAMPLE_MODELS: Model[] = [
  { id: "claude-sonnet", label: "Claude Sonnet", provider: "anthropic", tier: "standard", enabled: true, available: true, supports_tools: true, supports_vision: true, context: 200000, input_per_mtok: "3.00", output_per_mtok: "15.00" },
  { id: "claude-haiku", label: "Claude Haiku", provider: "anthropic", tier: "small", enabled: true, available: true, supports_tools: true, supports_vision: true, context: 200000, input_per_mtok: "1.00", output_per_mtok: "5.00" },
];

export const sampleTokens = (): ModelToken[] => [
  { id: "tok-1", name: "Laptop", purpose: "builder", prefix: "zlm_k3J9xQp2", created_at: ago(60 * 24 * 9), last_used_at: ago(45), revoked_at: null },
  { id: "tok-2", name: "CI pipeline", purpose: "builder", prefix: "zlm_Wq7TnA0d", created_at: ago(60 * 24 * 20), last_used_at: ago(60 * 24 * 12), revoked_at: ago(60 * 24 * 10) },
];

export const sampleNotifications = (): Notification[] => [
  { id: "n-1", title: "Lead Qualifier needs attention", body: "2 of 5 checks failed on the last build.", at: ago(60 * 5), read: false },
  { id: "n-2", title: "help.acme.com finished indexing", body: "323 pages are ready for Customer Support Agent.", at: ago(60 * 26), read: false },
  { id: "n-3", title: "Daily Report Bot paused", body: "Its schedule is paused. Resume it when you're ready.", at: ago(60 * 24 * 3), read: true },
];
