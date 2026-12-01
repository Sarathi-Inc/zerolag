// A task's events as a plain timeline (Activity's task detail), without React. The live panel's
// folding (plan, note, steps) is lib/task-test.ts; this lists every step in order.
import type { TaskEvent, TaskStatus } from "./data/types";
import { applyEvent, emptyProgress } from "./task-test";

export const STATUS_WORDS: Record<TaskStatus, string> = {
  queued: "Queued",
  running: "Running",
  succeeded: "Finished",
  failed: "Failed",
  cancelled: "Cancelled",
  stopped: "Stopped at a limit",
  interrupted: "Interrupted",
};

/** Each tool step in plain words. */
export const STEP_WORDS: Record<string, string> = {
  web_search: "Searched the web",
  read_page: "Read a page",
  fetch_json: "Fetched public data",
  calculator: "Calculated",
  datetime_now: "Checked the date and time",
  knowledge: "Knowledge search",
};

export interface TimelineEntry {
  seq: number;
  kind: "status" | "plan" | "note" | "tool" | "items" | "limit";
  text: string;
  /** a tool step: did it work */
  ok?: boolean;
  detail?: string;
  sources?: string[];
}

const obj = (d: unknown): Record<string, unknown> => (d && typeof d === "object" ? (d as Record<string, unknown>) : {});
const str = (v: unknown): string | null => (typeof v === "string" && v ? v : null);

/** The events (oldest first) as timeline entries. `marker` events are bookkeeping and never show;
 *  a run of `item_done` events is one line, so a 200-item batch doesn't bury the rest. */
export function timeline(events: TaskEvent[]): TimelineEntry[] {
  const out: TimelineEntry[] = [];
  let run: { seq: number; n: number; failed: number } | null = null;
  const flush = () => {
    if (!run) return;
    const text = `${run.n} item${run.n === 1 ? "" : "s"} done${run.failed ? ` (${run.failed} failed)` : ""}`;
    out.push({ seq: run.seq, kind: "items", text });
    run = null;
  };
  for (const e of events) {
    const d = obj(e.data);
    if (e.type === "item_done") {
      run = run ?? { seq: e.seq, n: 0, failed: 0 };
      run.n += 1;
      if (d.status === "failed") run.failed += 1;
      continue;
    }
    let entry: TimelineEntry | null = null;
    switch (e.type) {
      case "status": {
        const s = str(d.status) as TaskStatus | null;
        if (s) entry = { seq: e.seq, kind: "status", text: STATUS_WORDS[s] ?? s, detail: str(d.error) ?? undefined };
        break;
      }
      case "plan": {
        const plan = applyEvent(emptyProgress(), e).plan;
        const done = plan.filter((i) => i.status === "done").length;
        if (plan.length) entry = { seq: e.seq, kind: "plan", text: `Plan: ${done} of ${plan.length} steps done` };
        break;
      }
      case "note": {
        const text = str(d.text);
        const sources = Array.isArray(d.sources) ? d.sources.filter((x): x is string => typeof x === "string") : [];
        if (text) entry = { seq: e.seq, kind: "note", text, sources };
        break;
      }
      case "tool_call": {
        const name = str(d.name);
        if (name) entry = { seq: e.seq, kind: "tool", text: STEP_WORDS[name] ?? name, ok: d.ok === true, detail: str(d.error) ?? undefined };
        break;
      }
      case "limit": {
        const reason = str(d.reason);
        if (reason) entry = { seq: e.seq, kind: "limit", text: reason };
        break;
      }
    }
    if (!entry) continue; // markers and unknown types: not shown, and they don't split a run of items
    flush();
    out.push(entry);
  }
  flush();
  return out;
}
