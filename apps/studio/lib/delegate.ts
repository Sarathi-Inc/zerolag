/** Delegate: one task, start to finish. Its data and the task state the page shows.
 *  A task is an Assistant thread; the calls stay under /api/assistant. */
import { api } from "./api";
import { formatUsd } from "./money";
import {
  currentStep,
  isActiveJob,
  planSteps,
  str,
  type Job,
  type Msg,
  type ThreadState,
  type ThreadSummary,
} from "./assistant";

export type TaskSummary = { spent_usd: string; seconds: number; jobs: number };
export type StepSummary = { seq: number; tool: string; summary: string; status: string; at: string };
export type Source = { n: number; title: string; url: string | null };
export type PlanState = "done" | "now" | "todo";
export type TaskStatus = "idle" | "working" | "waiting" | "asking" | "done" | "stopped" | "error";

/** A job's tool steps in words, oldest first (built from each step's input, never its result). */
export const getSteps = (jobId: string) =>
  api<{ steps: StepSummary[] }>(`/api/assistant/jobs/${jobId}/steps`).then((r) => r.steps);

const ms = (iso: string | null | undefined) => (iso ? Date.parse(iso) : NaN);

/** The latest job ended by asking the person a question (`ask_person`): it is done, and the
 *  latest message Delegate wrote is a `question`. The person's answer starts the next job. */
export function isAsking(job: Job | null, msgs: Msg[]): boolean {
  if (job?.status !== "done") return false;
  for (let i = msgs.length - 1; i >= 0; i--) if (msgs[i].role === "assistant") return msgs[i].kind === "question";
  return false;
}

function latestPlan(msgs: Msg[]): Msg | null {
  for (let i = msgs.length - 1; i >= 0; i--) if (msgs[i].kind === "plan") return msgs[i];
  return null;
}

/**
 * The latest plan's steps with their state: before the step the latest progress names `done`,
 * that step `now`, the rest `todo`. Every step is `done` once the latest job is done (unless it
 * ended asking a question), and while a later job (a follow-up that shared no plan of its own)
 * runs.
 * `job_id` is the job that shared the plan, whose tool steps list under it.
 */
export function planView(
  msgs: Msg[],
  job: Job | null = null,
): { steps: { text: string; state: PlanState }[]; job_id: string | null } | null {
  const plan = latestPlan(msgs);
  if (!plan) return null;
  const texts = planSteps(plan);
  if (!texts.length) return null;
  const earlier = !!job && !!plan.job_id && plan.job_id !== job.id;
  const finished = (job?.status === "done" && !isAsking(job, msgs)) || earlier;
  const current = currentStep(msgs, plan);
  return {
    job_id: plan.job_id ?? null,
    steps: texts.map((text, i) => ({
      text,
      state: finished || i + 1 < current ? "done" : i + 1 === current ? "now" : "todo",
    })),
  };
}

/** The tool steps grouped by the plan step they ran in: each goes under the latest progress
 *  posted before it (the first step when none was). */
export function stepGroups(msgs: Msg[], steps: StepSummary[], count: number): StepSummary[][] {
  const groups: StepSummary[][] = Array.from({ length: count }, () => []);
  if (!count) return groups;
  const plan = latestPlan(msgs);
  const at = plan ? msgs.indexOf(plan) : -1;
  const marks: { at: number; step: number }[] = [];
  for (const m of msgs.slice(at + 1)) {
    if (m.kind === "progress" && typeof m.body.step === "number") marks.push({ at: ms(m.created_at), step: m.body.step });
  }
  for (const s of steps) {
    const t = ms(s.at);
    let step = 1;
    for (const m of marks) if (m.at <= t) step = m.step;
    groups[Math.min(Math.max(step, 1), count) - 1].push(s);
  }
  return groups;
}

/** The sources a `result` message lists, numbered; a link only where `url` is set. */
export function resultSources(msg: Msg): Source[] {
  const raw = msg.body.sources;
  if (!Array.isArray(raw)) return [];
  const out: Source[] = [];
  for (const s of raw) {
    if (!s || typeof s !== "object") continue;
    const { n, title, url } = s as Record<string, unknown>;
    if (typeof n !== "number" || typeof title !== "string") continue;
    out.push({ n, title, url: typeof url === "string" && url ? url : null });
  }
  return out;
}

/** The source addresses a result's text may link to: each listed source's http(s) `url`. */
export function resultLinks(sources: Source[]): Set<string> {
  return new Set(sources.flatMap((s) => (s.url && /^https?:\/\//i.test(s.url) ? [s.url] : [])));
}

/** What Copy puts on the clipboard: the text, then its sources ("n. title – url"). */
export function copyText(text: string, sources: Source[]): string {
  if (!sources.length) return text;
  const lines = sources.map((s) => `${s.n}. ${s.title}${s.url ? ` – ${s.url}` : ""}`);
  return `${text}\n\nSources:\n${lines.join("\n")}`;
}

/** The latest `result` message, if any. */
export function latestResult(msgs: Msg[]): Msg | null {
  for (let i = msgs.length - 1; i >= 0; i--) if (msgs[i].kind === "result") return msgs[i];
  return null;
}

/** What the "done" receipt shows; null unless the latest job finished `done` with a result
 *  (not a question). */
export function receipt(
  job: Job | null,
  task: TaskSummary,
  msgs: Msg[],
): { seconds: number; steps: number; sources: number; spent: string } | null {
  if (job?.status !== "done" || isAsking(job, msgs)) return null;
  const result = latestResult(msgs);
  return {
    seconds: Math.round(task.seconds),
    steps: planView(msgs, job)?.steps.length ?? job.steps ?? 0,
    sources: result ? resultSources(result).length : 0,
    spent: formatUsd(Number(task.spent_usd) || 0),
  };
}

/** "42 s", "1 min 35 s". */
export function finishedIn(seconds: number): string {
  const s = Math.max(0, Math.round(seconds));
  return s < 60 ? `${s} s` : `${Math.floor(s / 60)} min ${s % 60} s`;
}

/** "1:35". */
export function clock(seconds: number): string {
  const s = Math.max(0, Math.floor(seconds));
  return `${Math.floor(s / 60)}:${String(s % 60).padStart(2, "0")}`;
}

export function taskStatus(job: Job | null, pendingOk: boolean, msgs: Msg[] = []): TaskStatus {
  if (!job) return "idle";
  if (isActiveJob(job)) return pendingOk || job.status === "waiting" ? "waiting" : "working";
  if (job.status === "done") return isAsking(job, msgs) ? "asking" : "done";
  if (job.status === "stopped") return "stopped";
  return "error";
}

/** The task's other jobs, so the current job's numbers can be added live as it polls. */
export function taskBase(task: TaskSummary, job: Job | null): { spent: number; seconds: number } {
  const spent = (Number(task.spent_usd) || 0) - (Number(job?.spent_usd) || 0);
  const seconds = (task.seconds || 0) - (job?.active_seconds || 0);
  return { spent: round(Math.max(0, spent), 6), seconds: Math.max(0, seconds) };
}
export function liveTotals(base: { spent: number; seconds: number }, job: Job | null): { spent: number; seconds: number } {
  return { spent: round(base.spent + (Number(job?.spent_usd) || 0), 6), seconds: base.seconds + (job?.active_seconds || 0) };
}
const round = (n: number, places: number) => Number(n.toFixed(places));

const MEMORY_TOOLS = new Set(["remember", "forget", "memory_search", "history_search"]);
const TOOL_LABEL: Record<string, string> = {
  web_search: "The web",
  read_page: "The web",
  browser_task: "Browser",
  knowledge_search: "Knowledge",
};

/** The distinct apps and tools a task used, in the order first used. */
export function usedFrom(steps: StepSummary[]): string[] {
  const out: string[] = [];
  for (const s of steps) {
    let label = TOOL_LABEL[s.tool];
    if (!label && MEMORY_TOOLS.has(s.tool)) label = "Memory";
    if (!label && (s.tool === "app_run" || s.tool === "app_propose")) label = s.summary.split(":")[0].trim();
    label ||= s.summary;
    if (label && !out.includes(label)) out.push(label);
  }
  return out;
}

/** The first message the person wrote: the task's title on its page. */
export function taskTitle(msgs: Msg[], fallback = ""): string {
  const first = msgs.find((m) => m.role === "user");
  return (first && str(first.body.text)) || fallback;
}

// When this browser last saw each finished task, so the ready page only points at a result
// the person hasn't opened yet. A convenience: it may be empty or unavailable.
export const SEEN_KEY = "zl-delegate-seen";
export type Seen = Record<string, string>;

export function readSeen(): Seen {
  try {
    const raw = typeof window === "undefined" ? null : window.localStorage.getItem(SEEN_KEY);
    const parsed: unknown = raw ? JSON.parse(raw) : {};
    return parsed && typeof parsed === "object" && !Array.isArray(parsed) ? (parsed as Seen) : {};
  } catch {
    return {};
  }
}

export function markSeen(threadId: string, at: string): void {
  try {
    if (typeof window === "undefined") return;
    const seen = readSeen();
    seen[threadId] = at;
    // keep the newest 50 only
    const kept = Object.entries(seen)
      .sort((a, b) => ms(b[1]) - ms(a[1]))
      .slice(0, 50);
    window.localStorage.setItem(SEEN_KEY, JSON.stringify(Object.fromEntries(kept)));
  } catch {
    // storage blocked: the pill just shows again
  }
}

/** The newest task that ended (not active) after it was last seen here, and no older than
 *  `since` when given. Whether it finished `done` is the caller's to check. */
export function unseenFinished(threads: ThreadSummary[], seen: Seen, since?: string): ThreadSummary | null {
  const floor = since ? ms(since) : -Infinity;
  for (const t of threads) {
    if (t.active) continue;
    const at = ms(t.updated_at);
    if (!(at >= floor)) continue;
    const saw = ms(seen[t.id]);
    if (Number.isFinite(saw) && saw >= at) continue;
    return t;
  }
  return null;
}

export type DotState = "working" | "waiting" | "asking" | "done";
/** The sidebar dot's words, after "Delegate, ". */
export const DOT_LABEL: Record<DotState, string> = {
  working: "working",
  waiting: "waiting for your OK",
  asking: "has a question for you",
  done: "finished",
};

/**
 * The sidebar's Delegate dot: `waiting` while a Delegate OK waits and `asking` while one of
 * its questions waits for an answer (Home's `delegate` need), `working` while a task is
 * active, `unseen` for the newest task that ended after it was last seen here (the caller
 * checks it finished `done` with a result before showing it), else null.
 */
export function delegateDot(
  threads: ThreadSummary[],
  oksWaiting: number,
  seen: Seen,
  since?: string,
  asksWaiting = 0,
): { state: "waiting" | "asking" | "working" | "unseen"; threadId: string | null } | null {
  if (oksWaiting > 0) return { state: "waiting", threadId: null };
  if (asksWaiting > 0) return { state: "asking", threadId: null };
  const active = threads.find((t) => t.active);
  if (active) return { state: "working", threadId: active.id };
  const recent = unseenFinished(threads, seen, since);
  return recent ? { state: "unseen", threadId: recent.id } : null;
}

// --- History: every past task, a page at a time --------------------------------------------------

export const HISTORY_HREF = "/delegate/history";
export const HISTORY_PER = 25;

/** The history page's address for a search and a page (page 1 and an empty search are left out). */
export function historyHref(q: string, page: number): string {
  const p = new URLSearchParams();
  if (q.trim()) p.set("q", q.trim());
  if (page > 1) p.set("page", String(page));
  const s = p.toString();
  return s ? `${HISTORY_HREF}?${s}` : HISTORY_HREF;
}

/** A positive whole page number from the URL, else 1. */
export function pageParam(raw: string | null): number {
  const n = Number(raw);
  return Number.isInteger(n) && n > 1 ? n : 1;
}

const STATE_LABEL: Record<ThreadState, string> = {
  done: "Done",
  asking: "Needs your answer",
  waiting: "Waiting for your OK",
  working: "Working",
  stopped: "Stopped",
  error: "Didn't finish",
  idle: "Not started",
};

/** What a task's state chip says. */
export const stateLabel = (state: ThreadState | undefined): string => STATE_LABEL[state ?? "idle"];

export type DayGroup = "Today" | "Yesterday" | "This week" | "Earlier";
const DAY_MS = 24 * 60 * 60 * 1000;
const startOfDay = (d: Date) => new Date(d.getFullYear(), d.getMonth(), d.getDate());

function dayGroup(iso: string, now: Date): DayGroup {
  const today = startOfDay(now);
  const at = new Date(iso);
  if (at >= today) return "Today";
  // Calendar days in the browser's zone (a DST change makes a day 23 or 25 hours).
  const days = Math.round((today.getTime() - startOfDay(at).getTime()) / DAY_MS);
  if (days <= 1) return "Yesterday";
  if (days < 7) return "This week";
  return "Earlier";
}

/** Tasks under Today / Yesterday / This week / Earlier, from `updated_at` in the browser's zone,
 *  in that order and keeping the list's order; empty groups are left out. */
export function groupByDay<T extends { updated_at: string }>(
  threads: T[],
  now: Date,
): { label: DayGroup; threads: T[] }[] {
  const order: DayGroup[] = ["Today", "Yesterday", "This week", "Earlier"];
  const groups = new Map<DayGroup, T[]>();
  for (const t of threads) {
    const g = dayGroup(t.updated_at, now);
    groups.set(g, [...(groups.get(g) ?? []), t]);
  }
  return order.flatMap((label) => (groups.has(label) ? [{ label, threads: groups.get(label)! }] : []));
}

const HM = new Intl.DateTimeFormat("en-GB", { hour: "2-digit", minute: "2-digit", hour12: false });
const WEEKDAY = new Intl.DateTimeFormat("en-GB", { weekday: "short" });
const DAY_MONTH = new Intl.DateTimeFormat("en-GB", { day: "numeric", month: "short" });
const DAY_MONTH_YEAR = new Intl.DateTimeFormat("en-GB", { day: "numeric", month: "short", year: "numeric" });

/** When a task last changed: "Just now", "5 min ago" and "2 h ago" today, "Mon 14:20" this
 *  week, "3 Dec" before (with the year when it isn't this one). */
export function relativeTime(iso: string, now: Date): string {
  const at = new Date(iso);
  const group = dayGroup(iso, now);
  if (group === "Today") {
    const mins = Math.max(0, Math.floor((now.getTime() - at.getTime()) / 60_000));
    if (mins < 1) return "Just now";
    if (mins < 60) return `${mins} min ago`;
    return `${Math.floor(mins / 60)} h ago`;
  }
  if (group !== "Earlier") return `${WEEKDAY.format(at)} ${HM.format(at)}`;
  return (at.getFullYear() === now.getFullYear() ? DAY_MONTH : DAY_MONTH_YEAR).format(at);
}
