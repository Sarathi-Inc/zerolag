// Domain types for the studio data seam. Where the zerolag API exists the
// shapes mirror it (ModelToken, UsageSummary, Model); the rest follow the
// Level 1 design and may be reshaped behind the seam later.

export type Status =
  | "connected"
  | "enabled"
  | "active"
  | "draft"
  | "processing"
  | "indexed"
  | "syncing"
  | "needs_attention"
  | "failed"
  | "paused"
  | "waiting"
  | "in_progress"
  | "completed";

export type AgentStatus = "active" | "draft" | "needs_attention" | "paused";
export type AgentTemplate = "chat" | "io";

export interface Agent {
  id: string;
  name: string;
  description: string;
  status: AgentStatus;
  template: AgentTemplate;
  model: string;
  updatedAt: string;
}

export type RunKind = "run" | "tool" | "browser" | "schedule" | "error";
export interface Run {
  id: string;
  kind: RunKind;
  title: string;
  detail: string;
  at: string;
  durationMs: number;
  status: Status;
  retries: number;
}

export interface Version {
  id: string;
  summary: string;
  author: string;
  source: "builder" | "manual" | "restore";
  createdAt: string;
  current: boolean;
}

export type MetricTone = "good" | "bad" | "neutral";
export interface Metric {
  label: string;
  value: string;
  delta: string;
  tone: MetricTone;
}
export interface Deployment {
  agentId: string;
  status: "live" | "paused";
  version: string;
  updatedAt: string;
  endpoints: { api: string; mcp: string; a2a: string };
  metrics: Metric[];
}

export interface Template {
  id: string;
  name: string;
  description: string;
  icon: "headset" | "pen" | "tag" | "notes";
  prompt: string;
  group: string;
}

// --- API mirrors -----------------------------------------------------------
export interface ModelToken {
  id: string;
  name: string;
  purpose: string;
  prefix: string;
  created_at: string;
  last_used_at: string | null;
  revoked_at: string | null;
}
export interface UsageSummary {
  spent_usd: string;
  cap_usd: string;
  remaining_usd: string;
  resets_at: string;
}
export interface Model {
  id: string;
  label: string;
  provider: string;
  tier: string;
  enabled: boolean;
  available: boolean;
  supports_tools: boolean;
  supports_vision: boolean;
  context: number;
  input_per_mtok: string;
  output_per_mtok: string;
}
export interface UsageBreakdown {
  daily: { date: string; spent_usd: number }[];
  byModel: { label: string; spent_usd: number }[];
  byAgent: { label: string; spent_usd: number }[];
}

export interface Notification {
  id: string;
  title: string;
  body: string;
  at: string;
  read: boolean;
}

// --- Testing playground ----------------------------------------------------
export interface TestReply {
  text: string;
  tool: { name: string; input: string; output: string } | null;
  citations: string[];
  latencyMs: number;
}

// --- Creation --------------------------------------------------------------
export type PrdField =
  | "name" | "job" | "template" | "input" | "output"
  | "rules" | "outOfScope" | "tone" | "examples" | "modelTier";

export type ModelTierName = "small" | "standard";

export interface Prd {
  version: number;
  name: string;
  job: string;
  template: AgentTemplate;
  input: string;
  output: string;
  rules: string[];
  outOfScope: string[];
  tone: string;
  examples: { input: string; checks: string[] }[];
  /** chosen by the server from the plan's complexity; the person may switch small ↔ standard on approve */
  modelTier: { tier: ModelTierName; reason: string; modelId: string };
  /** fields that differ from the previous version (diff highlight) */
  changed?: PrdField[];
}

export interface QuestionOption {
  id: string;
  label: string;
}
export interface DraftQuestion {
  id: string;
  text: string;
  options: QuestionOption[];
  allowOther?: boolean;
  /** option id or free text, once answered ("Skip" when skipped) */
  answer?: string;
}
export interface DraftMessage {
  id: string;
  role: "user" | "assistant";
  text: string;
  checklist?: string[];
  question?: DraftQuestion;
}


/** Server-owned project states (Plan 3 adds building and ready). */
export type DraftStatus = "conversing" | "prd" | "approved";
/** A project in the creation flow, as GET /api/projects/{id} returns it. */
export interface Draft {
  id: string;
  prompt: string;
  title: string;
  status: DraftStatus;
  messages: DraftMessage[];
  prd: Prd | null;
  createdAt: string;
  updatedAt: string;
}
/** A row of GET /api/projects. */
export interface ProjectSummary {
  id: string;
  title: string;
  status: DraftStatus;
  updatedAt: string;
  /** 0 for a project nobody has written in yet */
  messageCount: number;
}
