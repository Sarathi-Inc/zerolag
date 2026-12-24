import { api } from "./api";

/** Typed client for /api/assistant (the chat that does things with your apps, the web and a browser). */

export type JobStatus = "running" | "waiting" | "done" | "error" | "stopped";
export type MsgKind =
  | "text"
  | "plan"
  | "progress"
  | "approval"
  | "browser"
  | "employee"
  | "memory"
  | "question"
  | "result"
  | "error";

export interface Msg {
  id: string;
  role: "user" | "assistant";
  kind: MsgKind;
  body: Record<string, unknown>;
  created_at: string;
  /** the job that posted it; null for the owner's own turns (absent on a message added locally) */
  job_id?: string | null;
}
export interface Job {
  id: string;
  status: JobStatus;
  steps?: number;
  error?: string | null;
  /** model spend so far, USD as a decimal string ("0.12") */
  spent_usd?: string;
  /** time spent working, waits excluded */
  active_seconds?: number;
  started_at?: string;
  ended_at?: string | null;
}
/** A task's state from its latest job: `asking` when it ended with a question, `waiting` when an
 *  OK is pending, `idle` before any job. */
export type ThreadState = "idle" | "working" | "waiting" | "asking" | "done" | "stopped" | "error";
export interface ThreadSummary {
  id: string;
  title: string;
  updated_at: string;
  active: boolean;
  private?: boolean;
  created_at?: string;
  state?: ThreadState;
  /** started by a personal token: read-only, with "From outside · <token name>" in `source` */
  outside?: boolean;
  source?: string | null;
}
/** One page of Delegate's tasks, newest first. */
export interface ThreadPage {
  threads: ThreadSummary[];
  total: number;
  page: number;
  per: number;
}
export interface ThreadQuery {
  page?: number;
  per?: number;
  /** a case-insensitive title match */
  q?: string;
}
export interface Thread {
  id: string;
  title: string;
  messages: Msg[];
  job: Job | null;
  private?: boolean;
  outside?: boolean;
  source?: string | null;
  /** the task's (thread's) jobs together: spend as a decimal string, working time, how many */
  spent_usd?: string;
  seconds?: number;
  jobs?: number;
}
export interface Events {
  messages: Msg[];
  job: Job | null;
}
export interface EmployeeBody {
  name: string;
  why: string;
  request: string;
  project_id?: string;
}

const B = "/api/assistant";

/** The list's query string: only what's set (page 1, the default per and an empty search are left out). */
export function threadsQuery({ page, per, q }: ThreadQuery = {}): string {
  const p = new URLSearchParams();
  if (page && page > 1) p.set("page", String(page));
  if (per) p.set("per", String(per));
  const query = q?.trim();
  if (query) p.set("q", query);
  const s = p.toString();
  return s ? `?${s}` : "";
}
/** A page of Delegate's tasks (25 by default, at most 100), newest first. */
export const listThreads = (opts: ThreadQuery = {}) => api<ThreadPage>(`${B}/threads${threadsQuery(opts)}`);
/** The newest 100 tasks: enough for what runs, waits or finished lately (the dot and the pills). */
export const RECENT_THREADS = 100;
// Tasks started in this tab and not opened yet: whatever they bring on first load (a question
// Delegate asked straight away) arrived while the person was there.
const justStarted = new Set<string>();
export async function startThread(message: string, isPrivate = false) {
  const r = await api<{ thread_id: string; job_id: string }>(`${B}/threads`, {
    method: "POST",
    body: { message, private: isPrivate },
  });
  justStarted.add(r.thread_id);
  return r;
}
/** True once for a task this tab just started (then forgotten). */
export const takeJustStarted = (id: string) => justStarted.delete(id);
export const getThread = (id: string) => api<Thread>(`${B}/threads/${id}`);
export const sendMessage = (id: string, message: string) =>
  api<{ job_id: string }>(`${B}/threads/${id}/messages`, { method: "POST", body: { message } });
export const getEvents = (id: string, after?: string) =>
  api<Events>(`${B}/threads/${id}/events${after ? `?after=${encodeURIComponent(after)}` : ""}`);
export const stopJob = (jobId: string) => api<void>(`${B}/jobs/${jobId}/stop`, { method: "POST" });
/** The owner's Assistant agent id (null until it first runs), for its standing permissions. Never shown. */
export const getIdentity = () => api<{ agent_id: string | null }>(`${B}/identity`).then((r) => r.agent_id);
export const createEmployee = (messageId: string) =>
  api<{ project_id: string }>(`${B}/messages/${messageId}/create-employee`, { method: "POST" });

export const POLL_EVERY_MS = 2000;
export const EMPLOYEE_TITLE = "Create an AI employee for this";
/** Introduces the request the builder will start from, so it reads as Delegate's words. */
export const EMPLOYEE_SUGGESTS = "Delegate suggests:";

/** A job is active while it runs or waits on the person. */
export const isActiveJob = (job: Job | null | undefined) => job?.status === "running" || job?.status === "waiting";
/** The composer is locked while a job is active. */
export const composerLocked = isActiveJob;

export const str = (v: unknown): string => (typeof v === "string" ? v : "");

/** Merges new messages into the list by id, keeping order. */
export function mergeMessages(old: Msg[], incoming: Msg[]): Msg[] {
  const seen = new Set(old.map((m) => m.id));
  const fresh = incoming.filter((m) => !seen.has(m.id));
  return fresh.length ? [...old, ...fresh] : old;
}

export const planSteps = (m: Msg): string[] =>
  Array.isArray(m.body.steps) ? m.body.steps.filter((s): s is string => typeof s === "string") : [];

/** The 1-based step the Assistant is on: the latest progress message after (or any for) this plan. */
export function currentStep(messages: Msg[], plan: Msg): number {
  const at = messages.findIndex((m) => m.id === plan.id);
  let step = 0;
  for (const m of messages.slice(at + 1)) {
    if (m.kind === "plan") break;
    if (m.kind === "progress" && typeof m.body.step === "number") step = m.body.step;
  }
  return step;
}

/** The plan's job has posted its final answer (a `result` after the plan, from the same job when
 *  both carry one), so every step shows done, even ones it never marked with a progress message. */
export function planFinished(messages: Msg[], plan: Msg): boolean {
  const at = messages.findIndex((m) => m.id === plan.id);
  if (at < 0) return false;
  for (const m of messages.slice(at + 1)) {
    if (m.kind === "plan") return false;
    if (m.kind === "result" && (!plan.job_id || !m.job_id || m.job_id === plan.job_id)) return true;
  }
  return false;
}

/** What the employee card's button says and whether it can be clicked. */
export function employeeButton(body: EmployeeBody, creating: boolean): { label: string; disabled: boolean } {
  if (body.project_id) return { label: "Open", disabled: false };
  if (creating) return { label: "Creating…", disabled: true };
  return { label: "Create", disabled: false };
}

/** Where a created AI employee opens. */
export const projectHref = (projectId: string) => `/agents/${projectId}`;
/** A Delegate task (an Assistant thread). */
export const threadHref = (id: string) => `/delegate/${id}`;

/**
 * The job whose final answer `msg` is, when it can be rated: an assistant `result` that is the
 * last result its job posted, and the job isn't the thread's current one unless that has
 * finished (`done`). Null otherwise: a running or waiting job, one that failed or was stopped,
 * a message with no job.
 */
export function finalAnswerJob(msg: Msg, all: Msg[], job: Job | null): string | null {
  const id = msg.job_id;
  if (msg.role !== "assistant" || msg.kind !== "result" || !id) return null;
  if (job?.id === id && job.status !== "done") return null;
  const last = all.filter((m) => m.kind === "result" && m.job_id === id).at(-1);
  return last?.id === msg.id ? id : null;
}

