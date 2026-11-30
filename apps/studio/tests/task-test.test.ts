import { createElement } from "react";
import { renderToStaticMarkup } from "react-dom/server";
import { describe, expect, it, vi } from "vitest";
import type { TaskEvent, TaskPlan } from "@/lib/data";
import {
  ITEMS_PAGE,
  applyEvent,
  backoffMs,
  budgetWarning,
  emptyProgress,
  firstPage,
  followTask,
  pagerLoaded,
  pagerNext,
  pagerPrev,
  parseItems,
  taskBody,
  type StreamFn,
} from "@/lib/task-test";
import { RichText } from "@/components/studio/rich-text";

const ev = (seq: number, type: string, data: unknown = {}): TaskEvent => ({ seq, type, data });
const noSleep = () => Promise.resolve();

/** A stream that plays one script per connection: events, then how it ended. */
function scripted(conns: { events: TaskEvent[]; end: "ended" | "dropped" }[]) {
  const calls: (string | null)[] = [];
  const stream: StreamFn = async ({ lastEventId, onEvent }) => {
    calls.push(lastEventId);
    const c = conns.shift() ?? { events: [], end: "dropped" as const };
    for (const e of c.events) onEvent(e);
    return c.end;
  };
  return { stream, calls };
}

describe("followTask (reconnects)", () => {
  it("reconnects after a drop with the last id, and never repeats an event", async () => {
    const { stream, calls } = scripted([
      { events: [ev(1, "status", { status: "running" }), ev(2, "plan")], end: "dropped" },
      // the server replays 2 after a restart: it is not shown twice
      { events: [ev(2, "plan"), ev(3, "note"), ev(4, "status", { status: "succeeded" })], end: "ended" },
    ]);
    const got: number[] = [];
    const end = await followTask({ stream, onEvent: (e) => got.push(e.seq), signal: new AbortController().signal, sleep: noSleep });
    expect(end).toBe("done");
    expect(calls).toEqual([null, "2"]);
    expect(got).toEqual([1, 2, 3, 4]);
  });

  it("reconnects when the stream closes without the final event (a restart)", async () => {
    const { stream, calls } = scripted([
      { events: [ev(1, "status", { status: "running" })], end: "ended" },
      { events: [ev(2, "status", { status: "cancelled" })], end: "ended" },
    ]);
    const end = await followTask({ stream, onEvent: () => {}, signal: new AbortController().signal, sleep: noSleep });
    expect(end).toBe("done");
    expect(calls).toEqual([null, "1"]);
  });

  it("gives up after 5 tries in a row with backoff, and says the live view is lost", async () => {
    const { stream, calls } = scripted([]);
    const waits: number[] = [];
    const end = await followTask({
      stream,
      onEvent: () => {},
      signal: new AbortController().signal,
      sleep: async (ms) => void waits.push(ms),
    });
    expect(end).toBe("lost");
    expect(calls).toHaveLength(6); // the first connection, then 5 tries
    expect(waits).toEqual([1, 2, 3, 4, 5].map(backoffMs));
    expect(waits[1]).toBeGreaterThan(waits[0]);
  });

  it("starts counting tries again once events arrive", async () => {
    const { stream } = scripted([
      { events: [], end: "dropped" },
      { events: [], end: "dropped" },
      { events: [], end: "dropped" },
      { events: [], end: "dropped" },
      { events: [ev(1, "plan")], end: "dropped" },
      { events: [], end: "dropped" },
      { events: [], end: "dropped" },
      { events: [ev(2, "status", { status: "succeeded" })], end: "ended" },
    ]);
    const end = await followTask({ stream, onEvent: () => {}, signal: new AbortController().signal, sleep: noSleep });
    expect(end).toBe("done");
  });

  it("stops at once when the caller aborts (leaving the tab)", async () => {
    const ctl = new AbortController();
    const stream = vi.fn<StreamFn>(async ({ signal }) => {
      ctl.abort();
      expect(signal.aborted).toBe(true);
      return "ended";
    });
    const end = await followTask({ stream, onEvent: () => {}, signal: ctl.signal, sleep: noSleep });
    expect(end).toBe("aborted");
    expect(stream).toHaveBeenCalledTimes(1);
  });

  it("starts after the given seq when it reattaches", async () => {
    const { stream, calls } = scripted([{ events: [ev(8, "status", { status: "failed" })], end: "ended" }]);
    await followTask({ stream, after: 7, onEvent: () => {}, signal: new AbortController().signal, sleep: noSleep });
    expect(calls).toEqual(["7"]);
  });

  it("ends when the task is found over though its final event never came", async () => {
    const { stream, calls } = scripted([
      { events: [ev(1, "plan")], end: "ended" },
      { events: [], end: "ended" },
    ]);
    const end = await followTask({
      stream,
      onEvent: () => {},
      isOver: async () => true,
      signal: new AbortController().signal,
      sleep: noSleep,
    });
    expect(end).toBe("done");
    expect(calls).toEqual([null, "1"]); // one last read for what is left
  });
});

describe("applyEvent (the live panel)", () => {
  it("builds the checklist, latest note, items, tool steps and status, once per seq", () => {
    let p = emptyProgress();
    const events = [
      ev(1, "status", { status: "running" }),
      ev(2, "plan", { items: [{ text: "Search", status: "doing" }, { text: "Write", status: "todo" }] }),
      ev(3, "tool_call", { name: "web_search", ok: true, urls: ["https://a.example"] }),
      ev(3, "tool_call", { name: "web_search", ok: true, urls: [] }),
      ev(4, "note", { id: 1, text: "Found A", sources: ["https://a.example"] }),
      ev(5, "item_done", { index: 0, status: "succeeded" }),
      ev(6, "item_done", { index: 1, status: "failed", error: "No page." }),
      ev(7, "marker", { started: "k" }),
      ev(8, "status", { status: "succeeded" }),
    ];
    for (const e of events) p = applyEvent(p, e);
    expect(p.plan.map((i) => i.text)).toEqual(["Search", "Write"]);
    expect(p.note?.text).toBe("Found A");
    expect(p.itemsDone).toBe(2);
    expect(p.steps).toHaveLength(1);
    expect(p.steps[0]).toMatchObject({ name: "web_search", ok: true, urls: ["https://a.example"] });
    expect(p.status).toBe("succeeded");
    expect(p.lastSeq).toBe(8);
  });
});

describe("item paging", () => {
  it("pages 50 at a time, forward and back", () => {
    expect(ITEMS_PAGE).toBe(50);
    let p = pagerLoaded(firstPage(), "50");
    expect(p).toMatchObject({ at: 0, cursor: null, next: "50" });
    p = pagerNext(p);
    expect(p).toMatchObject({ at: 1, cursor: "50", next: null });
    p = pagerLoaded(p, "100");
    p = pagerNext(p);
    expect(p).toMatchObject({ at: 2, cursor: "100" });
    p = pagerPrev(p);
    expect(p).toMatchObject({ at: 1, cursor: "50", next: "100" });
    p = pagerPrev(pagerPrev(p));
    expect(p).toMatchObject({ at: 0, cursor: null });
  });
  it("does not move past the last page", () => {
    const p = pagerLoaded(firstPage(), null);
    expect(pagerNext(p)).toBe(p);
  });
});

describe("the form", () => {
  it("reads items one per line or as a JSON array, with a plain sentence otherwise", () => {
    expect(parseItems("a\n\n b \n")).toEqual({ items: ["a", "b"] });
    expect(parseItems('[{"name":"x"}, 2]')).toEqual({ items: [{ name: "x" }, 2] });
    expect(parseItems("[1, 2")).toEqual({ error: "The items look like JSON but aren't valid. Fix the list or put one item per line." });
    expect(parseItems("  ")).toEqual({ error: "Add at least one item." });
  });

  const plan: TaskPlan = {
    shape: "research",
    limits: { timeMinutes: 30, toolCalls: 150, costUsd: 2 },
    concurrency: 3,
    itemConcurrency: 4,
    summary: false,
  };

  it("lets limits only go lower than the plan's", () => {
    expect(taskBody(plan, { text: "Look into X", limits: { costUsd: "0.5" } })).toEqual({
      body: { input: "Look into X", limits: { cost_usd: 0.5, time_minutes: 15 } },
    });
    // the time always goes along: the plan's when it is under the test cap
    const short = { ...plan, limits: { ...plan.limits, timeMinutes: 10 } };
    expect(taskBody(short, { text: "X", limits: {} })).toEqual({ body: { input: "X", limits: { time_minutes: 10 } } });
    expect(taskBody(plan, { text: "X", limits: { timeMinutes: "5" } })).toEqual({ body: { input: "X", limits: { time_minutes: 5 } } });
    expect(taskBody(plan, { text: "X", limits: { toolCalls: "200" } })).toEqual({
      error: "Tool calls can be at most 150, the plan's limit.",
    });
    expect(taskBody(plan, { text: "X", limits: { timeMinutes: "0" } })).toEqual({
      error: "Minutes must be a number above 0.",
    });
    expect(taskBody(plan, { text: " ", limits: {} })).toEqual({ error: "Say what the agent should work on." });
    expect(taskBody({ ...plan, shape: "batch" }, { text: "a\nb", limits: {} })).toEqual({
      body: { items: ["a", "b"], limits: { time_minutes: 15 } },
    });
  });

  it("warns when the cost limit is more than what is left of today's agent budget", () => {
    expect(budgetWarning(2, { agent_spent_usd: "4.5", agent_cap_usd: "5.00" })).toBe(
      "Today's remaining agent budget is $0.50, so this task may stop early.",
    );
    expect(budgetWarning(0.25, { agent_spent_usd: "4.5", agent_cap_usd: "5.00" })).toBeNull();
    expect(budgetWarning(2, null)).toBeNull();
  });
});

describe("the research report", () => {
  it("shows its headings and makes its sources links", () => {
    const out = renderToStaticMarkup(
      createElement(RichText, { text: "## Findings\nA is new.\n\n## Sources\n- https://a.example/x", links: true }),
    );
    expect(out).toContain("Findings</h");
    expect(out).toContain('href="https://a.example/x"');
    expect(out).toContain('rel="noopener noreferrer"');
    expect(out).not.toContain("## ");
  });
  it("never links anything but http(s)", () => {
    const out = renderToStaticMarkup(createElement(RichText, { text: "see javascript:alert(1)", links: true }));
    expect(out).not.toContain("href");
  });
});
