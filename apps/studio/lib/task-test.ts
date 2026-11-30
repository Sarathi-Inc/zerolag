// The Test tab of a long-running (`task`) agent, without React: following a task's events
// (reconnecting after a drop or a restart), folding them into the live panel, paging a batch's
// items, and reading the form. components/studio/task-test.tsx draws it.
import { formatUsd } from "./money";
import type { TaskEvent, TaskPlan, TaskRequest, TaskStatus } from "./data/types";

/** Preview tasks stop after this many minutes (the server's cap). */
export const TEST_CAP_MINUTES = 15;

export const TERMINAL: ReadonlySet<string> = new Set(["succeeded", "failed", "cancelled", "stopped", "interrupted"]);

/** A task's final `status` event. */
export function isFinal(e: TaskEvent): boolean {
  const s = (e.data as { status?: unknown } | null)?.status;
  return e.type === "status" && typeof s === "string" && TERMINAL.has(s);
}

// --- following the events ---------------------------------------------------------------------

export type StreamFn = (opts: {
  lastEventId: string | null;
  signal: AbortSignal;
  onEvent: (e: TaskEvent) => void;
}) => Promise<"ended" | "dropped">;

export const MAX_TRIES = 5;

/** The wait before try `n` (1-based): 0.5 s, 1 s, 2 s, 4 s, 8 s. */
export function backoffMs(n: number): number {
  return Math.min(8000, 500 * 2 ** (n - 1));
}

function wait(ms: number, signal: AbortSignal): Promise<void> {
  return new Promise((resolve) => {
    if (signal.aborted) return resolve();
    const t = setTimeout(done, ms);
    function done() {
      clearTimeout(t);
      signal.removeEventListener("abort", done);
      resolve();
    }
    signal.addEventListener("abort", done);
  });
}

/**
 * Follows a task's events until its final `status` event. A stream that drops, or closes
 * before the end (the agent restarted), is opened again after the last seq seen, with backoff;
 * an event at or below that seq is never passed on twice. After MAX_TRIES tries in a row with
 * no new event it gives up ("lost"). `isOver` (the task as polled) ends it when the task ended
 * without the stream saying so, after one last read. "aborted" once `signal` aborts.
 */
export async function followTask(opts: {
  stream: StreamFn;
  onEvent: (e: TaskEvent) => void;
  signal: AbortSignal;
  after?: number | null;
  isOver?: () => Promise<boolean>;
  sleep?: (ms: number, signal: AbortSignal) => Promise<void>;
  maxTries?: number;
}): Promise<"done" | "aborted" | "lost"> {
  const { signal } = opts;
  const sleep = opts.sleep ?? wait;
  const maxTries = opts.maxTries ?? MAX_TRIES;
  let last = opts.after ?? null;
  let tries = 0;
  let over = false;
  let finalRead = false;
  for (;;) {
    if (signal.aborted) return "aborted";
    let fresh = false;
    await opts.stream({
      lastEventId: last == null ? null : String(last),
      signal,
      onEvent: (e) => {
        if (signal.aborted || (last != null && e.seq <= last)) return;
        last = e.seq;
        fresh = true;
        if (isFinal(e)) over = true;
        opts.onEvent(e);
      },
    });
    if (signal.aborted) return "aborted";
    if (over || finalRead) return "done";
    if (opts.isOver) {
      let ended = false;
      try {
        ended = await opts.isOver();
      } catch {
        ended = false;
      }
      if (signal.aborted) return "aborted";
      if (ended) {
        finalRead = true;
        continue;
      }
    }
    tries = fresh ? 1 : tries + 1;
    if (tries > maxTries) return "lost";
    await sleep(backoffMs(tries), signal);
  }
}

// --- the live panel ---------------------------------------------------------------------------

export interface PlanItem {
  text: string;
  status: "todo" | "doing" | "done";
}

export interface ToolStep {
  seq: number;
  name: string;
  ok: boolean;
  error: string | null;
  urls: string[];
  item: number | null;
}

export interface Progress {
  lastSeq: number | null;
  status: TaskStatus | null;
  error: string | null;
  plan: PlanItem[];
  note: { text: string; sources: string[] } | null;
  itemsDone: number;
  steps: ToolStep[];
  /** why it stopped early, from a `limit` event */
  limit: string | null;
}

export function emptyProgress(): Progress {
  return { lastSeq: null, status: null, error: null, plan: [], note: null, itemsDone: 0, steps: [], limit: null };
}

const obj = (d: unknown): Record<string, unknown> => (d && typeof d === "object" ? (d as Record<string, unknown>) : {});
const str = (v: unknown): string | null => (typeof v === "string" ? v : null);
const strings = (v: unknown): string[] => (Array.isArray(v) ? v.filter((x): x is string => typeof x === "string") : []);

/** The panel after one event; an event at or below the last seq (a replay) changes nothing. */
export function applyEvent(p: Progress, e: TaskEvent): Progress {
  if (p.lastSeq != null && e.seq <= p.lastSeq) return p;
  const next: Progress = { ...p, lastSeq: e.seq };
  const d = obj(e.data);
  switch (e.type) {
    case "status": {
      const s = str(d.status);
      if (s) next.status = s as TaskStatus;
      next.error = str(d.error);
      break;
    }
    case "plan":
      next.plan = (Array.isArray(d.items) ? d.items : []).flatMap((i) => {
        const it = obj(i);
        const text = str(it.text);
        const status = str(it.status);
        return text ? [{ text, status: status === "done" || status === "doing" ? status : "todo" } as PlanItem] : [];
      });
      break;
    case "note": {
      const text = str(d.text);
      if (text) next.note = { text, sources: strings(d.sources) };
      break;
    }
    case "item_done":
      next.itemsDone = p.itemsDone + 1;
      break;
    case "tool_call": {
      const name = str(d.name);
      if (name) {
        next.steps = [
          ...p.steps,
          {
            seq: e.seq,
            name,
            ok: d.ok === true,
            error: str(d.error),
            urls: strings(d.urls),
            item: typeof d.item === "number" ? d.item : null,
          },
        ];
      }
      break;
    }
    case "limit":
      next.limit = str(d.reason);
      break;
  }
  return next;
}

// --- a batch's items, 50 at a time -------------------------------------------------------------

export const ITEMS_PAGE = 50;

/** Where the item table is: the cursors of the pages seen so far, and the next page's. */
export interface Pager {
  cursors: (string | null)[];
  at: number;
  /** the cursor of the page shown */
  cursor: string | null;
  /** the cursor after it, once loaded (null: the last page) */
  next: string | null;
}

export function firstPage(): Pager {
  return { cursors: [null], at: 0, cursor: null, next: null };
}

export function pagerLoaded(p: Pager, next: string | null): Pager {
  return { ...p, next };
}

export function pagerNext(p: Pager): Pager {
  if (!p.next) return p;
  const cursors = [...p.cursors.slice(0, p.at + 1), p.next];
  return { cursors, at: p.at + 1, cursor: p.next, next: null };
}

export function pagerPrev(p: Pager): Pager {
  if (p.at === 0) return p;
  return { cursors: p.cursors, at: p.at - 1, cursor: p.cursors[p.at - 1], next: p.cursors[p.at] };
}

// --- the form ---------------------------------------------------------------------------------

/** Items one per line, or a JSON array. */
export function parseItems(text: string): { items: unknown[] } | { error: string } {
  const t = text.trim();
  if (!t) return { error: "Add at least one item." };
  if (t.startsWith("[")) {
    try {
      const v: unknown = JSON.parse(t);
      if (Array.isArray(v) && v.length) return { items: v };
      if (Array.isArray(v)) return { error: "Add at least one item." };
    } catch {
      /* falls through */
    }
    return { error: "The items look like JSON but aren't valid. Fix the list or put one item per line." };
  }
  return { items: t.split("\n").map((l) => l.trim()).filter(Boolean) };
}

export interface LimitFields {
  timeMinutes?: string;
  toolCalls?: string;
  costUsd?: string;
}

const LIMITS = [
  { key: "timeMinutes", api: "time_minutes", words: "Minutes", int: true },
  { key: "toolCalls", api: "tool_calls", words: "Tool calls", int: true },
  { key: "costUsd", api: "cost_usd", words: "Cost", int: false },
] as const;

/** The task request from the form, or the first problem as a plain sentence. Limits are
 *  optional and may only be lower than the plan's; the time is at most the test cap. */
export function taskBody(plan: TaskPlan, form: { text: string; limits: LimitFields }): { body: TaskRequest } | { error: string } {
  const body: TaskRequest = {};
  if (plan.shape === "batch") {
    const parsed = parseItems(form.text);
    if ("error" in parsed) return parsed;
    body.items = parsed.items;
  } else {
    const t = form.text.trim();
    if (!t) return { error: "Say what the agent should work on." };
    body.input = t;
  }
  const limits: NonNullable<TaskRequest["limits"]> = {};
  for (const l of LIMITS) {
    const raw = form.limits[l.key]?.trim();
    if (!raw) continue;
    const n = Number(raw);
    if (!Number.isFinite(n) || n <= 0 || (l.int && !Number.isInteger(n))) {
      return { error: l.int && Number.isFinite(n) && n > 0 ? `${l.words} must be a whole number.` : `${l.words} must be a number above 0.` };
    }
    const cap = plan.limits[l.key];
    if (n > cap) {
      const shown = l.key === "costUsd" ? formatUsd(cap) : String(cap);
      return { error: `${l.words} can be at most ${shown}, the plan's limit.` };
    }
    limits[l.api] = n;
  }
  // Always send the time: the server fills a missing one with the 15-minute test cap, which
  // the agent refuses when its plan allows less.
  limits.time_minutes = Math.min(limits.time_minutes ?? plan.limits.timeMinutes, TEST_CAP_MINUTES);
  body.limits = limits;
  return { body };
}

/** GET /api/usage/today's agent share, as strings. */
export interface AgentToday {
  agent_spent_usd: string;
  agent_cap_usd: string;
}

/** The warning when a task's cost limit is more than what is left of today's agent share. */
export function budgetWarning(costLimit: number, today: AgentToday | null): string | null {
  if (!today) return null;
  const left = Math.max(0, Number(today.agent_cap_usd) - Number(today.agent_spent_usd));
  if (!Number.isFinite(left) || costLimit <= left) return null;
  return `Today's remaining agent budget is ${formatUsd(left)}, so this task may stop early.`;
}
