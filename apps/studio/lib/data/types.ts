// Domain types for the studio data seam. Where the zerolag API exists the
// shapes mirror it (ModelToken, UsageReport, Model); the rest follow the
// Level 1 design and may be reshaped behind the seam later.

import type { DraftChange } from "../agent-change";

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
export type AgentTemplate = "chat" | "io" | "task" | "employee";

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
/** Where spend came from: model calls by token purpose (builder, preview, agent, dev), and built-in tool calls. */
export type UsageSource =
  | "builder"
  | "test"
  | "deployed"
  | "api"
  | "tools"
  | "knowledge"
  | "assistant"
  | "employees"
  | "other";

/** GET /api/usage?days= and GET /api/projects/{id}/usage?days= (amounts in USD). */
export interface UsageReport {
  /** for one project, `spentUsd` is its own spend today and `accountSpentUsd` the account's (which the cap counts) */
  today: {
    spentUsd: number;
    /** null for a collaborator: the owner's account figures stay private */
    accountSpentUsd?: number | null;
    capUsd: number | null;
    /** account-wide, even for one project: what deployed agents spent today, and their share of the cap */
    agentSpentUsd: number | null;
    agentCapUsd: number | null;
    resetsAt: string;
  };
  /** every UTC day in the window, oldest first, zero-filled */
  daily: { date: string; costUsd: number; calls: number }[];
  byModel: { modelId: string; label: string; costUsd: number; calls: number; inputTokens: number; outputTokens: number }[];
  bySource: { source: UsageSource; costUsd: number; calls: number }[];
  /** projectId null: building agents (or other calls with no agent) */
  byAgent: { projectId: string | null; name: string; costUsd: number; calls: number }[];
  /** built-in tool calls (web search, page reads, ...), biggest cost first */
  byTool?: { tool: string; calls: number; costUsd: number }[];
  totals: { costUsd: number; calls: number };
}

/** Which running copy of the agent its runs were read from. */
export type RunSource = "deployed" | "test";

/** One run from the agent's own history (GET /api/projects/{id}/runs). */
export interface ProjectRun {
  id: string;
  createdAt: string;
  status: string;
  input: string;
  output: string | null;
  model: string | null;
  inputTokens: number | null;
  outputTokens: number | null;
  latencyMs: number | null;
  error: string | null;
  conversationId: string | null;
  /** a field was cut short (the list keeps 4 KB of each; a single run up to 64 KB) */
  truncated?: boolean;
}

export interface RunsPage {
  source: RunSource | null;
  runs: ProjectRun[];
  nextCursor: string | null;
  /** a plain sentence when the running agent's history couldn't be read */
  error?: string | null;
}

/** A plan version (GET /api/projects/{id}/versions), newest first. */
export interface PlanVersion {
  version: number;
  createdAt: string;
  approvedAt: string | null;
  /** the plan fields this version changed; empty for the first */
  changed: string[];
  build: { status: BuildStatus; finishedAt: string | null; casesPassed: number; casesTotal: number } | null;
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
  | "rules" | "outOfScope" | "tone" | "examples" | "tools" | "modelTier" | "task" | "knowledge" | "memory" | "employee" | "team" | "skills";

/** The built-in tools a plan can give its agent (Zerolag's tool registry names). */
export type ToolName = "web_search" | "read_page" | "fetch_json" | "calculator" | "datetime_now" | "knowledge_search";

export type ModelTierName = "small" | "standard";

/** A long-running agent's limits (services/zerolag/zerolag/builder/prd.py TaskLimits). */
export interface TaskLimits {
  timeMinutes: number;
  toolCalls: number;
  costUsd: number;
}

/** A long-running agent's job settings (prd.py TaskPlan). */
export interface TaskPlan {
  shape: "research" | "batch";
  limits: TaskLimits;
  concurrency: number;
  itemConcurrency: number;
  summary: boolean;
}

/** What a chat agent remembers about each person (prd.py MemoryPlan). */
export interface MemoryPlan {
  /** kinds of facts it keeps, in plain words */
  remember: string[];
  /** null: kept until the person deletes it */
  retentionDays: number | null;
}

/** Where a knowledge agent's answers come from (prd.py KnowledgePlan). */
export interface KnowledgePlan {
  ownDocuments: boolean;
  /** company knowledge base names */
  companyKnowledge: string[];
  purpose: string;
  mustCite: boolean;
}

/** One piece of an AI employee's recurring work (services/zerolag/zerolag/employees/plan.py Routine). */
export interface EmployeeRoutinePlan {
  key: string;
  name: string;
  kind: "schedule" | "new_mail";
  /** a 5-field cron line in `timezone`; never shown as is */
  cron?: string | null;
  timezone: string;
  instructions: string;
  limits?: { maxSteps: number; maxUsd: string | number; maxMinutes: number } | null;
}

/** An AI employee's plan (plan.py EmployeePlan): the PRD's `employee` when its template is "employee". */
export interface EmployeePlan {
  role: { name: string; goals: string[]; instructions: string };
  /** `actions` null: every action of the app (risky ones still ask for approval) */
  apps: { app: string; actions: string[] | null }[];
  routines: EmployeeRoutinePlan[];
  knowledgeBases: string[];
  /** a plain sentence on what waits for approval */
  approvals: string;
}

/** One member of a lead's team in the plan (services/zerolag/zerolag/builder/prd.py TeamMember):
 *  an existing agent (`agentId`, reused as it is) or a new one planned with it (`draftKey`). */
export interface TeamPlanMember {
  role: string;
  why: string;
  agentId?: string | null;
  draftKey?: string | null;
}

/** A lead AI employee's team (prd.py TeamPlan). */
export interface TeamPlan {
  members: TeamPlanMember[];
  /** who asks whom for what, in plain words */
  how: string;
}

/** A team member as the plan view shows it (the draft's `team`, teams/drafts.py team_view). */
export interface TeamMemberView {
  role: string;
  why: string;
  /** planned with this team (built on approval) rather than one of the owner's agents */
  new: boolean;
  /** the member's agent (a new member's drafted project); null when not found */
  agentId: string | null;
  name: string | null;
  template: AgentTemplate | null;
  /** false: the reused agent was deleted or can't be a member any more */
  found: boolean;
  /** the lead can ask it now: an active employee or a deployed chat or io agent */
  ready: boolean;
  /** a new member's full latest plan; null for a reused agent */
  plan: Prd | null;
}

/** One step of a team build (GET /api/projects/{id}/team-build). */
export interface TeamBuildStep {
  name: string;
  kind: string;
  action: "build" | "activate" | "reuse";
  status: "waiting" | "running" | "done" | "failed";
  /** a plain sentence when this step failed */
  error: string | null;
  agentId: string | null;
}

/** A lead's latest team build: its new members built in order, then the lead. */
export interface TeamBuild {
  status: "building" | "ready" | "failed";
  steps: TeamBuildStep[];
  error: string | null;
}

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
  /** the built-in tools the agent may call; [] for an agent that answers from its instructions alone */
  tools: ToolName[];
  /** the job settings of a long-running (`task`) agent; absent for the other templates */
  task?: TaskPlan;
  /** a knowledge agent's documents; absent for other agents */
  knowledge?: KnowledgePlan;
  /** what a chat agent remembers about each person; absent for agents without memory */
  memory?: MemoryPlan | null;
  /** an AI employee's role, apps, routines and approvals; only when template is "employee" */
  employee?: EmployeePlan | null;
  /** an AI employee that leads a team (Level 9): its members and how they work together */
  team?: TeamPlan | null;
  /** the skills it can load when it needs them, each pinned to a version (absent: none) */
  skills?: { name: string; version: number }[];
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
  /** a user message a collaborator wrote: their email (the owner's own messages have none) */
  author?: string;
  /** "From outside · {token name}" when an AI tool sent it */
  via?: string;
  checklist?: string[];
  question?: DraftQuestion;
}


/** Server-owned project states. `approved` without a build is a plan approved before builds existed. */
export type DraftStatus = "conversing" | "prd" | "approved" | "building" | "ready" | "build_failed";

export type BuildStatus = "building" | "ready" | "build_failed";
export type BuildStageStatus = "waiting" | "in_progress" | "completed" | "failed";
/** One build stage, in order (services/zerolag/zerolag/generate/build.py STAGE_NAMES). */
export interface BuildStage {
  name: string;
  status: BuildStageStatus;
}
/** One test case's result. A case that failed once and passed on its rerun is `flaky`. */
export interface BuildCase {
  index: number;
  input: string | { role: "user" | "assistant"; content: string }[];
  passed: boolean;
  flaky: boolean;
  /** plain sentences, empty when it passed */
  failures: string[];
  /** a document check that waits until the agent has documents: not run, so neither passed nor failed (`passed` is false) */
  needs_documents?: boolean;
}
/** The latest build, as GET /api/projects/{id}/build returns it (`round` there only). */
export interface Build {
  status: BuildStatus;
  stages: BuildStage[];
  cases: BuildCase[];
  /** the package checks that failed on the last try (or why the agent didn't start), as plain sentences */
  checks?: string[];
  /** a plain sentence once the build failed */
  error: string | null;
  /** the template version the build used, and the latest one (null: no stored package) */
  templateVersion?: string | null;
  latestTemplateVersion?: string | null;
  /** the fix round in progress (0 for the first try) */
  round?: number;
}
/** Who is looking at a project: its owner, a co-editor from the owner's organisation, or a
 *  collaborator from outside it. */
export interface ProjectAccess {
  role: "owner" | "editor" | "collaborator";
  ownerEmail: string;
}

/** A project in the creation flow, as GET /api/projects/{id} returns it. */
export interface Draft {
  id: string;
  prompt: string;
  title: string;
  status: DraftStatus;
  messages: DraftMessage[];
  prd: Prd | null;
  /** the plan's company knowledge names that match no knowledge base now (deleted or renamed) */
  knowledgeMissing?: string[];
  /** the latest build, or null before the plan is approved */
  build: Build | null;
  /** a change to a built chat, io or task agent, or null */
  change: DraftChange | null;
  /** a ready build exists: the agent is built and its chat takes change requests */
  hasReadyBuild: boolean;
  /** the reader's role (a collaborator acts as the owner for this agent, minus owner-only things) */
  access?: ProjectAccess;
  /** a team lead's members as its plan shows them; null without a team */
  team?: TeamMemberView[] | null;
  /** a member drafted in a lead's team plan: its lead (approved only with its team) */
  teamLead?: { id: string; name: string } | null;
  createdAt: string;
  updatedAt: string;
}
/** A real agent's deployment (services/zerolag/zerolag/runtime/models.py DEPLOY_STATUSES). */
export type DeployState = "none" | "deploying" | "running" | "stopped" | "failed";

/** Where a deployed agent answers: all under Zerolag's /agents/<slug>. */
export interface Endpoints {
  rest: string;
  mcp: string;
  a2aCard: string;
  a2a: string;
}

/** GET/POST /api/projects/{id}/deployment|deploy|undeploy. */
export interface ProjectDeployment {
  slug: string | null;
  status: DeployState;
  endpoints: Endpoints | null;
  deployedAt: string | null;
  /** the version number the running agent was built from, when it has one */
  version?: number | null;
  /** a plain sentence when it failed or stopped by itself */
  error: string | null;
  /** only right after it was made (first deploy, or a rotation): never shown again */
  apiKey?: string;
  /** a long-running agent's webhook signing secret: shown once, like the key */
  webhookSecret?: string;
}

/** A row of GET /api/projects. */
export interface ProjectSummary {
  id: string;
  title: string;
  status: DraftStatus;
  updatedAt: string;
  /** 0 for a project nobody has written in yet */
  messageCount: number;
  /** its deployment's state; "running" shows as Live */
  deployment?: DeployState;
  /** its latest plan's one-line job (the Agents list's second line) */
  job?: string;
  /** the live version's number */
  version?: number;
  /** saved tests from its latest finished run */
  tests_passed?: number;
  tests_total?: number;
  /** this week (from Monday): an AI employee's finished jobs, a deployed agent's calls */
  runs_week?: number;
  /** an approval or an improvement waits for the person, or (an AI employee) it stopped */
  needs_you?: boolean;
}

// --- Long-running (task) agents ---------------------------------------------------------------

export type TaskStatus = "queued" | "running" | "succeeded" | "failed" | "cancelled" | "stopped" | "interrupted";

/** Token and cost counters, in the agent's own snake_case keys (preview calls). */
export interface PreviewTaskUsage {
  tokens_in: number | null;
  tokens_out: number | null;
  cost_usd: number | null;
  tool_calls: number | null;
  running_s: number | null;
}

/** A task as the agent shows it, relayed by the preview routes (snake_case). */
export interface PreviewTask {
  id: string;
  status: TaskStatus;
  shape: "research" | "batch";
  created_at: string | null;
  started_at: string | null;
  finished_at: string | null;
  usage: PreviewTaskUsage;
  limits: { time_minutes: number; tool_calls: number; cost_usd: number };
  progress: {
    items_done: number;
    items_total: number;
    plan_done: number;
    plan_total: number;
    last_note: string | null;
  };
  error: string | null;
  /** only once the task has ended */
  result?: unknown;
}

export interface PreviewTaskItem {
  index: number;
  status: string;
  input: unknown;
  result: unknown;
  error: string | null;
  usage: Partial<PreviewTaskUsage> | null;
}

/** The body of a new task (the agent's POST /v1/tasks). */
export interface TaskRequest {
  input?: unknown;
  items?: unknown[];
  instruction?: string;
  limits?: { time_minutes?: number; tool_calls?: number; cost_usd?: number };
  webhook_url?: string;
}

/** One task event: `seq` is the stream's `id`, `type` its `event`, `data` the parsed JSON. */
export interface TaskEvent {
  seq: number;
  type: string;
  data: unknown;
  truncated?: boolean;
}

/** A task in the activity list and detail (camelCase; GET /api/projects/{id}/tasks). */
export interface Task {
  id: string;
  status: TaskStatus | null;
  shape: "research" | "batch" | null;
  createdAt: string | null;
  startedAt: string | null;
  finishedAt: string | null;
  usage: { tokensIn: number | null; tokensOut: number | null; costUsd: number | null; toolCalls: number | null; runningS: number | null };
  limits: { timeMinutes: number | null; toolCalls: number | null; costUsd: number | null };
  progress: {
    itemsDone: number | null;
    itemsTotal: number | null;
    planDone: number | null;
    planTotal: number | null;
    lastNote: string | null;
  };
  error: string | null;
  result: string | null;
  truncated: boolean;
}

export interface TaskItem {
  index: number;
  status: string | null;
  input: string | null;
  result: string | null;
  error: string | null;
  usage: Task["usage"];
  truncated: boolean;
}

export interface TasksPage {
  source: "deployed" | "test" | null;
  tasks: Task[];
  nextCursor: string | null;
  error: string | null;
}

/** GET /api/projects/{id}/tasks/{task_id}: the task, its first items and events. */
export interface TaskDetail extends Task {
  items: TaskItem[];
  itemsNextCursor: string | null;
  events: TaskEvent[];
  moreEvents: boolean;
}
