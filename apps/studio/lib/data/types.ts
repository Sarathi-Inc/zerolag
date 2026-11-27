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
export type CapabilityKey = "knowledge" | "tools" | "browser" | "skills" | "memory" | "schedule";

export interface Agent {
  id: string;
  name: string;
  description: string;
  status: AgentStatus;
  template: AgentTemplate;
  model: string;
  updatedAt: string;
  capabilities: Record<CapabilityKey, { count: number; state: Status }>;
}

export type SourceKind = "file" | "website" | "connected";
export interface KnowledgeSource {
  id: string;
  agentId: string;
  kind: SourceKind;
  name: string;
  /** e.g. "4.2 MB · 124 pages" or "323 pages · Auto-sync (daily)" */
  detail: string;
  status: Status;
}
export interface AddSourceInput {
  kind: SourceKind;
  name: string;
  detail?: string;
}

export interface Tool {
  id: string;
  name: string;
  description: string;
  status: Status;
  health: "healthy" | "degraded";
  lastUsedAt: string | null;
  scopes: string[];
  secretSet: boolean;
}

export interface Skill {
  id: string;
  name: string;
  description: string;
  version: string;
  status: Status;
  enabled: boolean;
  instructions?: string;
  inputs?: string;
  outputs?: string;
  toolNames?: string[];
}
export interface SkillInput {
  name: string;
  description: string;
  instructions: string;
  inputs: string;
  outputs: string;
  toolNames: string[];
}

export interface ToolCatalogItem {
  id: string;
  name: string;
  description: string;
  scopes: string[];
  /** label of the credential the tool needs, or null when none */
  secretLabel: string | null;
}

export interface RetrievalSettings {
  citations: boolean;
  topK: number;
}

export type ApprovalGate = "purchases" | "payments" | "forms" | "messages";
export interface BrowserSettings {
  enabled: boolean;
  domains: string[];
  /** names only, never the secret */
  credentialRefs: string[];
  allowDownloads: boolean;
  allowUploads: boolean;
  screenshots: boolean;
  traces: boolean;
  approvals: Record<ApprovalGate, boolean>;
}

export interface MemoryEntry {
  id: string;
  scope: "user" | "agent";
  kind: "conversation" | "persistent";
  text: string;
  createdAt: string;
}
export interface MemoryPolicy {
  scope: string;
  retentionDays: number;
}

export interface Schedule {
  id: string;
  name: string;
  /** human-readable, timezone always included */
  summary: string;
  timezone: string;
  status: Status;
  nextRunAt: string | null;
  lastRunAt: string | null;
  failureHandling: string;
  /** structured form of the summary; absent on sample records, parsed from the summary then */
  repeat?: "once" | "recurring";
  frequency?: string;
  date?: string;
  time?: string;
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

export interface Integration {
  id: string;
  name: string;
  description: string;
  category: string;
  /** shown in the Connect dialog: what connecting lets agents do */
  grants: string;
  connected: boolean;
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
}
