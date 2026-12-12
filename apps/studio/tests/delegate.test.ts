import { afterEach, describe, expect, it, vi } from "vitest";
import { threadHref, type Job, type Msg, type ThreadSummary } from "@/lib/assistant";
import {
  SEEN_KEY,
  clock,
  copyText,
  delegateDot,
  DOT_LABEL,
  finishedIn,
  getSteps,
  liveTotals,
  markSeen,
  planView,
  readSeen,
  receipt,
  resultLinks,
  resultSources,
  stepGroups,
  taskBase,
  taskStatus,
  unseenFinished,
  usedFrom,
  type StepSummary,
} from "@/lib/delegate";

const msg = (id: string, kind: Msg["kind"], body: Record<string, unknown>, at = "2026-12-12T10:00:00Z", job_id = "j1"): Msg => ({
  id,
  role: kind === "text" ? "user" : "assistant",
  kind,
  body,
  created_at: at,
  job_id,
});
const job = (status: Job["status"], over: Partial<Job> = {}): Job => ({ id: "j1", status, ...over });
const plan = msg("p", "plan", { steps: ["Find", "Read", "Write"] }, "2026-12-12T10:00:00Z");
const progress = (step: number, at: string) => msg(`g${step}`, "progress", { step, text: `step ${step}` }, at);
const task = { spent_usd: "0.12", seconds: 95, jobs: 1 };

afterEach(() => {
  vi.unstubAllGlobals();
});

describe("getSteps", () => {
  it("reads the job's steps", async () => {
    const steps = [{ seq: 1, tool: "web_search", summary: "Searched the web for “x”", status: "ok", at: "2026-12-12T10:00:01Z" }];
    const fn = vi.fn(async () => new Response(JSON.stringify({ steps }), { status: 200 }));
    vi.stubGlobal("fetch", fn);
    expect(await getSteps("j1")).toEqual(steps);
    expect((fn.mock.calls[0] as unknown as [string])[0]).toBe("/api/assistant/jobs/j1/steps");
  });
});

describe("planView", () => {
  it("is null without a plan", () => {
    expect(planView([msg("a", "text", { text: "hi" })])).toBeNull();
  });
  it("marks steps before the current progress step done and after it todo", () => {
    const v = planView([plan, progress(1, "2026-12-12T10:00:05Z"), progress(2, "2026-12-12T10:00:09Z")], job("running"));
    expect(v?.steps.map((s) => s.state)).toEqual(["done", "now", "todo"]);
    expect(v?.steps[0].text).toBe("Find");
    expect(v?.job_id).toBe("j1");
  });
  it("uses the latest plan", () => {
    const second = msg("p2", "plan", { steps: ["Shorten"] }, "2026-12-12T10:05:00Z", "j2");
    const v = planView([plan, progress(3, "2026-12-12T10:00:09Z"), second], job("running", { id: "j2" }));
    expect(v?.steps).toEqual([{ text: "Shorten", state: "todo" }]);
  });
  it("marks every step done while a planless follow-up job runs", () => {
    const v = planView([plan, progress(2, "2026-12-12T10:00:05Z")], job("running", { id: "j2" }));
    expect(v?.steps.map((s) => s.state)).toEqual(["done", "done", "done"]);
    expect(v?.job_id).toBe("j1");
  });
  it("marks every step done when the latest job is done", () => {
    const v = planView([plan, progress(1, "2026-12-12T10:00:05Z")], job("done"));
    expect(v?.steps.every((s) => s.state === "done")).toBe(true);
  });
});

describe("stepGroups", () => {
  const step = (seq: number, at: string): StepSummary => ({ seq, tool: "web_search", summary: `s${seq}`, status: "ok", at });
  it("puts each tool step under the plan step it ran in", () => {
    const msgs = [plan, progress(1, "2026-12-12T10:00:05Z"), progress(3, "2026-12-12T10:00:20Z")];
    const groups = stepGroups(msgs, [step(1, "2026-12-12T10:00:02Z"), step(2, "2026-12-12T10:00:06Z"), step(3, "2026-12-12T10:00:21Z")], 3);
    expect(groups.map((g) => g.map((s) => s.seq))).toEqual([[1, 2], [], [3]]);
  });
});

describe("receipt", () => {
  const result = msg("r", "result", {
    text: "Done [1] [2]",
    sources: [
      { n: 1, title: "A", url: "https://a.example" },
      { n: 2, title: "B", url: null },
    ],
  });
  it("receipt only for a finished job", () => {
    for (const s of ["stopped", "error", "running", "waiting"] as const) expect(receipt(job(s), task, [plan, result])).toBeNull();
    expect(receipt(null, task, [plan, result])).toBeNull();
    expect(receipt(job("done"), task, [plan, result])).toEqual({ seconds: 95, steps: 3, sources: 2, spent: "$0.12" });
  });
  it("says how long it took", () => {
    expect(finishedIn(42)).toBe("42 s");
    expect(finishedIn(95)).toBe("1 min 35 s");
    expect(clock(95)).toBe("1:35");
    expect(clock(5)).toBe("0:05");
  });
});

describe("resultSources", () => {
  it("keeps well-formed sources only", () => {
    const m = msg("r", "result", { text: "x", sources: [{ n: 1, title: "A", url: "https://a" }, { n: "2" }, { n: 3, title: "C" }] });
    expect(resultSources(m)).toEqual([
      { n: 1, title: "A", url: "https://a" },
      { n: 3, title: "C", url: null },
    ]);
    expect(resultSources(msg("r", "result", { text: "x" }))).toEqual([]);
  });
});

describe("taskStatus", () => {
  it("follows the job", () => {
    expect(taskStatus(null, false)).toBe("idle");
    expect(taskStatus(job("running"), false)).toBe("working");
    expect(taskStatus(job("waiting"), false)).toBe("waiting");
    expect(taskStatus(job("done"), false)).toBe("done");
    expect(taskStatus(job("stopped"), false)).toBe("stopped");
    expect(taskStatus(job("error"), false)).toBe("error");
  });
  it("is waiting when a pending OK exists", () => {
    expect(taskStatus(job("running"), true)).toBe("waiting");
  });
});

describe("live totals", () => {
  it("adds the current job to the task's other jobs", () => {
    const base = taskBase({ spent_usd: "0.50", seconds: 100, jobs: 2 }, job("running", { spent_usd: "0.20", active_seconds: 40 }));
    expect(base).toEqual({ spent: 0.3, seconds: 60 });
    expect(liveTotals(base, job("running", { spent_usd: "0.25", active_seconds: 50 }))).toEqual({ spent: 0.55, seconds: 110 });
  });
});

describe("usedFrom", () => {
  it("lists distinct apps and tools", () => {
    const s = (tool: string, summary: string): StepSummary => ({ seq: 1, tool, summary, status: "ok", at: "" });
    expect(
      usedFrom([
        s("app_run", "Gmail: Fetch emails"),
        s("app_propose", "Gmail: Send email"),
        s("web_search", "Searched the web for “x”"),
        s("read_page", "Read a.example"),
        s("browser_task", "Used the browser: x"),
        s("knowledge_search", "Searched your knowledge for “y”"),
        s("memory_search", "Checked what it remembers"),
        s("datetime_now", "Datetime now"),
      ]),
    ).toEqual(["Gmail", "The web", "Browser", "Knowledge", "Memory", "Datetime now"]);
  });
});

describe("seen tasks", () => {
  const t = (id: string, updated_at: string, active = false): ThreadSummary => ({ id, title: id, updated_at, active });
  function stubStorage(initial: Record<string, string> = {}) {
    const store = { ...initial };
    vi.stubGlobal("window", {
      localStorage: {
        getItem: (k: string) => store[k] ?? null,
        setItem: (k: string, v: string) => {
          store[k] = v;
        },
      },
    });
    return store;
  }
  it("remembers when a task was seen", () => {
    const store = stubStorage();
    markSeen("t1", "2026-12-12T10:00:00Z");
    expect(JSON.parse(store[SEEN_KEY])).toEqual({ t1: "2026-12-12T10:00:00Z" });
    expect(readSeen()).toEqual({ t1: "2026-12-12T10:00:00Z" });
  });
  it("is safe when storage throws", () => {
    vi.stubGlobal("window", {
      localStorage: {
        getItem: () => {
          throw new Error("blocked");
        },
        setItem: () => {
          throw new Error("blocked");
        },
      },
    });
    expect(readSeen()).toEqual({});
    expect(() => markSeen("t1", "2026-12-12T10:00:00Z")).not.toThrow();
  });
  it("unseenFinished ignores threads seen after they ended", () => {
    const threads = [t("t2", "2026-12-12T10:00:00Z"), t("t1", "2026-12-12T09:00:00Z")];
    expect(unseenFinished(threads, { t2: "2026-12-12T10:01:00Z" })?.id).toBe("t1");
    expect(unseenFinished(threads, { t2: "2026-12-12T09:59:00Z" })?.id).toBe("t2");
    expect(unseenFinished(threads, { t1: "2026-12-12T09:00:00Z", t2: "2026-12-12T10:00:00Z" })).toBeNull();
  });
  it("skips active threads and old ones", () => {
    expect(unseenFinished([t("t1", "2026-12-12T10:00:00Z", true)], {})).toBeNull();
    expect(unseenFinished([t("t1", "2026-12-10T10:00:00Z")], {}, "2026-12-11T10:00:00Z")).toBeNull();
  });
});

describe("thread links", () => {
  it("open in Delegate", () => {
    expect(threadHref("t9")).toBe("/delegate/t9");
  });
});

describe("delegateDot", () => {
  const t = (id: string, updated_at: string, active = false): ThreadSummary => ({ id, title: id, updated_at, active });
  const old = t("t0", "2026-12-12T08:00:00Z");
  it("is amber while a Delegate OK waits, before anything else", () => {
    expect(delegateDot([t("t1", "2026-12-12T10:00:00Z", true)], 1, {})).toEqual({ state: "waiting", threadId: null });
  });
  it("is the accent while a task works", () => {
    expect(delegateDot([t("t1", "2026-12-12T10:00:00Z", true), old], 0, {})).toEqual({ state: "working", threadId: "t1" });
  });
  it("points at a task that ended and wasn't seen, for the caller to check it finished", () => {
    expect(delegateDot([old], 0, {})).toEqual({ state: "unseen", threadId: "t0" });
    expect(delegateDot([old], 0, { t0: "2026-12-12T08:01:00Z" })).toBeNull();
    expect(delegateDot([old], 0, {}, "2026-12-12T09:00:00Z")).toBeNull();
  });
  it("names each state for people who can't see the dot", () => {
    expect(DOT_LABEL.working).toBe("working");
    expect(DOT_LABEL.waiting).toBe("waiting for your OK");
    expect(DOT_LABEL.done).toBe("finished");
  });
});

describe("copyText", () => {
  it("appends the sources, one line each, with no url when there is none", () => {
    const sources = [
      { n: 1, title: "B pricing", url: "https://b.example/pricing" },
      { n: 2, title: "C pricing", url: null },
    ];
    expect(copyText("Cheapest is B [1].", sources)).toBe(
      "Cheapest is B [1].\n\nSources:\n1. B pricing – https://b.example/pricing\n2. C pricing",
    );
  });
  it("is just the text without sources", () => {
    expect(copyText("Done.", [])).toBe("Done.");
  });
});

describe("resultLinks", () => {
  it("is the http(s) urls of the sources only", () => {
    const links = resultLinks([
      { n: 1, title: "a", url: "https://a.example/x" },
      { n: 2, title: "b", url: null },
      { n: 3, title: "c", url: "javascript:alert(1)" },
    ]);
    expect([...links]).toEqual(["https://a.example/x"]);
  });
});

describe("a task that asks a question", () => {
  const question = msg("q", "question", { text: "Which city?" });
  const answer = msg("a", "text", { text: "Lisbon" });
  it("is asking while its latest job ended with the question", () => {
    expect(taskStatus(job("done"), false, [plan, question])).toBe("asking");
    expect(taskStatus(job("done"), false, [question])).toBe("asking");
    // answered and finished: done again
    const result = msg("r", "result", { text: "Lisbon it is." });
    expect(taskStatus(job("done"), false, [question, answer, result])).toBe("done");
    // the answer's job runs: working
    expect(taskStatus(job("running"), false, [question, answer])).toBe("working");
  });
  it("has no receipt", () => {
    expect(receipt(job("done"), task, [plan, question])).toBeNull();
  });
  it("does not tick its plan done", () => {
    const v = planView([plan, progress(1, "2026-12-12T10:00:05Z"), question], job("done"));
    expect(v?.steps.map((s) => s.state)).not.toContain("done");
  });
  it("makes the sidebar dot amber, saying it has a question", () => {
    expect(delegateDot([], 0, {}, undefined, 1)).toEqual({ state: "asking", threadId: null });
    // an OK waiting still comes first
    expect(delegateDot([], 1, {}, undefined, 1)).toEqual({ state: "waiting", threadId: null });
    expect(DOT_LABEL.asking).toBe("has a question for you");
  });
});
