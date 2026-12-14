import { afterEach, describe, expect, it, vi } from "vitest";
import { createElement } from "react";
import { renderToStaticMarkup } from "react-dom/server";
import { ApiError } from "@/lib/api";
import {
  ImprovePanelView,
  SuggestBanner,
  approveAndRefresh,
  approveWith,
  runAction,
  versionWatcher,
  compareText,
  followImprovement,
  suggestText,
  IMPROVE_POLL_MS,
  builderAskHref,
  builderAskText,
  copyBuilderRequest,
  type ImprovePanelViewProps,
} from "@/components/studio/improve-panel";
import { askPrefill } from "@/lib/builder-ask";
import { Composer } from "@/components/studio/composer";
import { ChangesList } from "@/components/studio/project-changes";
import { FeedbackList, type FeedbackListProps } from "@/components/studio/project-feedback";
import { SavedTestsView, knownFailing, type SavedTestsViewProps } from "@/components/studio/saved-tests";
import {
  approveImprovement,
  discardImprovement,
  getLatestImprovement,
  retryImprovement,
  startImprovement,
  type Changes,
  type FeedbackItem,
  type Improvement,
  type LatestImprovement,
} from "@/lib/data";

const fb = (o: Partial<FeedbackItem> = {}): FeedbackItem => ({
  id: "f1",
  source: "caller",
  runId: "r1",
  rating: "down",
  correction: "Greet them by name",
  input: "hi",
  output: "Yo",
  history: [],
  hasUser: true,
  label: "fix",
  labelReason: null,
  duplicateOf: null,
  status: "proposed",
  statusText: "In v6 (proposed)",
  statusNote: null,
  draft: null,
  caseId: "k1",
  createdAt: "2026-12-09T10:00:00Z",
  updatedAt: "2026-12-09T10:00:00Z",
  ...o,
});

const imp = (o: Partial<Improvement> = {}): Improvement => ({
  id: "i1",
  status: "review",
  stage: null,
  attempt: 1,
  maxAttempts: 3,
  baseVersion: 5,
  proposedVersion: 6,
  sentence: "The agent now greets people by name.",
  oldRules: "- Be brief.",
  newRules: "- Be brief.\n- Greet people by name.",
  diff: [
    { op: " ", text: "- Be brief." },
    { op: "-", text: "- Say yo." },
    { op: "+", text: "- Greet people by name." },
  ],
  livePassed: 14,
  liveTotal: 17,
  candidatePassed: 16,
  candidateTotal: 17,
  regressions: 1,
  results: [
    { caseId: "k1", input: "hi there", live: false, candidate: true, regression: false, failures: [] },
    { caseId: "k2", input: "where is my order", live: true, candidate: false, regression: true, failures: ["It didn't mention the order."] },
  ],
  feedback: [fb()],
  error: null,
  canApprove: false,
  approveBlocked: "This proposal breaks saved tests that passed before, so it can't be approved.",
  canRetry: true,
  createdAt: "2026-12-10T10:00:00Z",
  finishedAt: "2026-12-10T10:05:00Z",
  ...o,
});

const noop = () => {};
const view = (o: Partial<ImprovePanelViewProps> = {}): ImprovePanelViewProps => ({
  latest: { improvement: imp(), waitingFixes: 0, suggest: false },
  sentence: imp().sentence ?? "",
  busy: false,
  error: null,
  onSentence: noop,
  onStart: noop,
  onApprove: noop,
  onRetry: noop,
  onDiscard: noop,
  ...o,
});
const html = (o: Partial<ImprovePanelViewProps> = {}) => renderToStaticMarkup(createElement(ImprovePanelView, view(o)));

afterEach(() => vi.unstubAllGlobals());

describe("Improve review", () => {
  it("renders the diff, the counts and a regression row", () => {
    const h = html();
    expect(h).toContain("v5: 14/17 → v6: 16/17");
    expect(h).toMatch(/data-op="\+"[^>]*>[^<]*\+ - Greet people by name\./);
    expect(h).toMatch(/data-op="-"[^>]*>[^<]*- - Say yo\./);
    expect(h).toContain("Regression");
    expect(h).toContain("where is my order");
    expect(h).toContain("It didn&#x27;t mention the order.");
    // the feedback behind it, with its status
    expect(h).toContain("Greet them by name");
    expect(h).toContain("In v6 (proposed)");
    // the sentence is editable, up to 200 characters
    expect(h).toContain('maxLength="200"');
    expect(h).toContain("The agent now greets people by name.");
  });

  it("disables Approve with the server's reason, and offers Try again and Discard", () => {
    const h = html();
    expect(h).toMatch(/<button[^>]*disabled=""[^>]*>Approve<\/button>/);
    expect(h).toContain("This proposal breaks saved tests that passed before, so it can&#x27;t be approved.");
    expect(h).toContain("Try again");
    expect(h).toContain("Discard");
    const ok = html({ latest: { improvement: imp({ canApprove: true, approveBlocked: null, canRetry: false, regressions: 0 }), waitingFixes: 0, suggest: false } });
    expect(ok).not.toMatch(/<button[^>]*disabled=""[^>]*>Approve<\/button>/);
    expect(ok).not.toContain("Try again");
  });

  it("approving sends the edited sentence", async () => {
    const approve = vi.fn(async () => ({}) as Changes);
    await approveWith(approve, "p1", imp(), "  The agent greets people warmly.  ");
    expect(approve).toHaveBeenCalledWith("p1", "i1", "The agent greets people warmly.", false);
    // unchanged or empty: the server keeps its own sentence
    await approveWith(approve, "p1", imp(), imp().sentence ?? "");
    expect(approve).toHaveBeenLastCalledWith("p1", "i1", undefined, false);
    await approveWith(approve, "p1", imp(), "   ");
    expect(approve).toHaveBeenLastCalledWith("p1", "i1", undefined, false);
  });

  it("shows the stage and attempt while running, and no Improve button", () => {
    const h = html({ latest: { improvement: imp({ status: "running", stage: "Building the candidate", attempt: 2 }), waitingFixes: 0, suggest: false } });
    expect(h).toContain("Building the candidate");
    expect(h).toContain("Attempt 2 of 3");
    expect(h).not.toContain(">Improve<");
    expect(h).not.toContain("Approve");
  });

  it("shows a failed improvement's error with Try again when allowed, and Discard", () => {
    const failed = imp({ status: "failed", error: "The improver couldn't write new rules.", canRetry: true });
    const h = html({ latest: { improvement: failed, waitingFixes: 0, suggest: false } });
    expect(h).toContain("The improver couldn&#x27;t write new rules.");
    expect(h).toContain("Try again");
    expect(h).toContain("Discard");
    expect(h).toContain(">Improve<"); // a failed one doesn't block a new start
    const noRetry = html({ latest: { improvement: { ...failed, canRetry: false }, waitingFixes: 0, suggest: false } });
    expect(noRetry).not.toContain("Try again");
  });

  it("turns a failure rules can't fix into a builder request, prefilled", () => {
    const reason = "It needs a refund tool <b>now</b> & more.";
    const failed = imp({
      status: "failed",
      error: "The improver couldn't fix this with rules alone: It needs a refund tool. Change the plan in the builder instead.",
      canRetry: false,
      builderRequest: reason,
    });
    const h = html({ projectId: "prj 1", employee: true, latest: { improvement: failed, waitingFixes: 0, suggest: false } });
    const text = "My agent's tests fail and learned rules can't fix it: It needs a refund tool <b>now</b> & more. Please change the plan so it can.";
    expect(builderAskText(reason)).toBe(text);
    const href = builderAskHref("prj 1", reason);
    expect(href).toBe(`/agents/new/prj%201?ask=${encodeURIComponent(text)}`);
    expect(h).toContain("Open the builder");
    const shown = /href="([^"]*)"/.exec(h.slice(h.indexOf("Builder request")))?.[1];
    expect(shown?.replaceAll("&#x27;", "'").replaceAll("&amp;", "&")).toBe(href);
    // the reason is model text: shown escaped, as plain text
    expect(h).toContain("It needs a refund tool &lt;b&gt;now&lt;/b&gt; &amp; more.");
    expect(h).not.toContain("<b>now</b>");
    // the builder's composer starts with it; the owner still presses Send
    expect(askPrefill(new URLSearchParams(href.split("?")[1]))).toBe(text);
    expect(askPrefill(new URLSearchParams(""))).toBe("");
    expect(askPrefill(new URLSearchParams(`ask=${"x".repeat(5000)}`)).length).toBe(2000);
    // no builder request: no button
    expect(html({ projectId: "p1", employee: true, latest: { improvement: { ...failed, builderRequest: null }, waitingFixes: 0, suggest: false } })).not.toContain("Open the builder");
    expect(h).not.toContain("Copy request");
  });

  it("offers a chat or io agent's builder request to copy, not the builder (closed after approval)", async () => {
    const reason = "It needs a refund tool <b>now</b> & more.";
    const failed = imp({ status: "failed", error: "x", canRetry: false, builderRequest: reason });
    const h = html({ projectId: "p1", latest: { improvement: failed, waitingFixes: 0, suggest: false } });
    expect(h).not.toContain("Open the builder");
    expect(h).not.toContain("/agents/new/");
    expect(h).toContain("Copy request");
    expect(h).toContain("Changing a built agent&#x27;s plan in the builder is coming later.");
    expect(h).toContain("It needs a refund tool &lt;b&gt;now&lt;/b&gt; &amp; more.");
    expect(h).not.toContain("<b>now</b>");
    // Copy request copies the same message the builder would get
    const writeText = vi.fn(async () => {});
    vi.stubGlobal("navigator", { clipboard: { writeText } });
    await copyBuilderRequest(reason);
    expect(writeText).toHaveBeenCalledWith(builderAskText(reason));
  });

  it("never prefills a disabled composer", () => {
    const on = renderToStaticMarkup(createElement(Composer, { placeholder: "Message Zerolag…", onSubmit: () => {}, initialValue: "Please change the plan." }));
    expect(on).toContain("Please change the plan.");
    const off = renderToStaticMarkup(createElement(Composer, { placeholder: "This plan is approved.", onSubmit: () => {}, disabled: true, initialValue: "Please change the plan." }));
    expect(off).not.toContain("Please change the plan.");
    expect(off).toContain("This plan is approved.");
  });

  it("shows Improve and the suggest banner when nothing is open", () => {
    const h = html({ latest: { improvement: null, waitingFixes: 4, suggest: true } });
    expect(h).toContain(">Improve<");
    expect(h).toContain("4 fixes from feedback are waiting. Improve the agent?");
    expect(html({ latest: { improvement: null, waitingFixes: 4, suggest: false } })).not.toContain("are waiting");
    expect(suggestText(3)).toBe("3 fixes from feedback are waiting. Improve the agent?");
    expect(suggestText(3, true)).toBe("3 fixes from feedback are waiting. Improve the AI employee?");
  });

  it("the banner sits beside Improve in Learning, with no link away", () => {
    const h = renderToStaticMarkup(createElement(SuggestBanner, { latest: { improvement: null, waitingFixes: 3, suggest: true } }));
    expect(h).toContain("3 fixes from feedback are waiting. Improve the agent?");
    expect(h).not.toContain("href=");
    expect(renderToStaticMarkup(createElement(SuggestBanner, { latest: { improvement: null, waitingFixes: 3, suggest: false } }))).toBe("");
  });

  it("reads counts without a proposed version", () => {
    expect(compareText(imp({ proposedVersion: null }))).toBe("v5: 14/17 → candidate: 16/17");
  });
});

describe("Improving by itself in the panel", () => {
  it("says what started an improvement the agent started by itself", () => {
    expect(html({ latest: { improvement: imp({ trigger: "weekly" }), waitingFixes: 0, suggest: false } })).toContain(
      "Started by itself: the weekly check found a test that broke",
    );
    expect(html({ latest: { improvement: imp({ status: "running", stage: "Writing new rules", trigger: "tidy" }), waitingFixes: 0, suggest: false } })).toContain(
      "Started by itself: a rule nobody needed for 90 days",
    );
    expect(html({ latest: { improvement: imp({ trigger: "owner" }), waitingFixes: 0, suggest: false } })).not.toContain("Started by");
  });

  it("shows why a waiting proposal asks, above Approve", () => {
    const reason = "Its rules are about actions that reach outside or about approvals.";
    const h = html({ latest: { improvement: imp({ askReason: reason, trigger: "fixes" }), waitingFixes: 0, suggest: false } });
    expect(h).toContain(reason);
    expect(h.indexOf(reason)).toBeLessThan(h.indexOf(">Approve<"));
    expect(html()).not.toContain("reach outside");
  });
});

describe("Improve polling", () => {
  const latest = (status: Improvement["status"]): LatestImprovement => ({ improvement: imp({ status }), waitingFixes: 0, suggest: false });

  it("polls every 3 s while running and stops when it ends", async () => {
    expect(IMPROVE_POLL_MS).toBe(3000);
    const seen: string[] = [];
    const sleeps: number[] = [];
    const get = vi.fn().mockResolvedValueOnce(latest("running")).mockResolvedValueOnce(latest("review"));
    await followImprovement({
      get,
      onLatest: (l) => seen.push(l.improvement?.status ?? "none"),
      onError: noop,
      isLive: () => true,
      sleep: async (ms) => void sleeps.push(ms),
    });
    expect(seen).toEqual(["running", "review"]);
    expect(sleeps).toEqual([3000, 3000]);
  });

  it("stops when unmounted", async () => {
    const get = vi.fn().mockResolvedValue(latest("running"));
    let live = true;
    await followImprovement({ get, onLatest: () => (live = false), onError: noop, isLive: () => live, sleep: async () => {} });
    expect(get).toHaveBeenCalledTimes(1);
  });

  it("stops on a 4xx with its sentence", async () => {
    const onError = vi.fn();
    await followImprovement({
      get: vi.fn().mockRejectedValue(new ApiError(404, "Not found")),
      onLatest: noop,
      onError,
      isLive: () => true,
      sleep: async () => {},
    });
    expect(onError).toHaveBeenCalledWith("Not found");
  });
});

describe("Improvements data", () => {
  const mockFetch = (body: unknown, status = 200) => {
    const f = vi.fn(async () => new Response(JSON.stringify(body), { status }));
    vi.stubGlobal("fetch", f);
    return f;
  };
  const call = (f: ReturnType<typeof mockFetch>, n = 0) => f.mock.calls[n] as unknown as [string, RequestInit];

  it("uses the relative improvements routes", async () => {
    let f = mockFetch({ improvement: null, waitingFixes: 0, suggest: false });
    await getLatestImprovement("p 1");
    expect(call(f)[0]).toBe("/api/projects/p%201/improvements/latest");

    f = mockFetch(imp(), 202);
    await startImprovement("p1");
    expect(call(f)[0]).toBe("/api/projects/p1/improvements");
    expect(call(f)[1].method).toBe("POST");
    expect(JSON.parse(call(f)[1].body as string)).toEqual({});

    f = mockFetch(imp(), 202);
    await retryImprovement("p1", "i 1");
    expect(call(f)[0]).toBe("/api/projects/p1/improvements/i%201/retry");
    expect(JSON.parse(call(f)[1].body as string)).toEqual({});

    f = mockFetch({ current: 6, live: null, versions: [], changes: [] });
    await approveImprovement("p1", "i1", "New sentence.");
    expect(call(f)[0]).toBe("/api/projects/p1/improvements/i1/approve");
    expect(JSON.parse(call(f)[1].body as string)).toEqual({ sentence: "New sentence." });
    f = mockFetch({ current: 6, live: null, versions: [], changes: [] });
    await approveImprovement("p1", "i1");
    expect(JSON.parse(call(f)[1].body as string)).toEqual({});

    f = mockFetch(imp({ status: "discarded" }));
    await discardImprovement("p1", "i1", "Too strict");
    expect(call(f)[0]).toBe("/api/projects/p1/improvements/i1/discard");
    expect(JSON.parse(call(f)[1].body as string)).toEqual({ reason: "Too strict" });
    f = mockFetch(imp({ status: "discarded" }));
    await discardImprovement("p1", "i1");
    expect(JSON.parse(call(f)[1].body as string)).toEqual({});
  });

  it("surfaces a refusal's sentence", async () => {
    mockFetch({ detail: "Approve or discard the proposal that's waiting first." }, 409);
    await expect(startImprovement("p1")).rejects.toMatchObject({ status: 409, detail: "Approve or discard the proposal that's waiting first." });
  });
});

describe("Improve version entries", () => {
  const changes: Changes = {
    current: 6,
    live: null,
    versions: [
      {
        number: 6,
        kind: "improve",
        summary: "The agent now greets people by name.",
        createdAt: "2026-12-10T10:00:00Z",
        planVersion: 3,
        casesPassed: 0,
        casesTotal: 0,
        improvement: {
          id: "i1",
          feedbackCount: 3,
          livePassed: 14,
          liveTotal: 17,
          candidatePassed: 17,
          candidateTotal: 17,
          approvedAt: "2026-12-10T10:00:00Z",
          diff: [{ op: "+", text: "- Greet people by name." }],
        },
      },
      { number: 5, kind: "build", summary: "Built", createdAt: "2026-12-09T10:00:00Z", planVersion: 3, casesPassed: 1, casesTotal: 1 },
    ],
    changes: [],
  };

  it("shows where it came from, its counts, the approval date and a diff toggle", () => {
    const h = renderToStaticMarkup(createElement(ChangesList, { data: changes, busy: false, onRevert: noop }));
    expect(h).toContain("From 3 feedback items");
    expect(h).toContain("14/17 → 17/17");
    expect(h).toContain("Approved 10 Dec 2026");
    expect(h).toMatch(/<details[^>]*><summary[^>]*>See the instruction change<\/summary>[\s\S]*\+ - Greet people by name\.[\s\S]*<\/details>/);
    // a plain build has none of it
    expect(h.match(/See the instruction change/g)).toHaveLength(1);
  });
});

describe("Known failing", () => {
  const base: SavedTestsViewProps = {
    cases: [
      { id: "k1", source: "feedback", case: { input: "hi" }, createdAt: "2026-12-08T10:00:00Z", updatedAt: "2026-12-08T10:00:00Z" },
      { id: "k2", source: "build", case: { input: "bye" }, createdAt: "2026-12-08T10:00:00Z", updatedAt: "2026-12-08T10:00:00Z" },
    ],
    unavailable: null,
    editor: null,
    error: null,
    versions: [],
    runVersion: null,
    run: null,
    running: false,
    knownFailing: new Set(["k1"]),
    onAdd: noop,
    onEdit: noop,
    onRemove: noop,
    onEditorText: noop,
    onSave: noop,
    onCancel: noop,
    onRunVersion: noop,
    onRun: noop,
  };

  it("tags a case that failed in the latest run on the current version", () => {
    const h = renderToStaticMarkup(createElement(SavedTestsView, base));
    expect(h.match(/Known failing/g)).toHaveLength(1);
    expect(h.indexOf("Known failing")).toBeLessThan(h.indexOf("bye"));
  });

  it("reads the failing cases from a finished run on the current version only", () => {
    const run = {
      id: "r",
      version: 6,
      status: "done" as const,
      passed: 1,
      total: 2,
      error: null,
      results: [
        { index: 0, input: "hi", passed: false, flaky: false, failures: ["x"], caseId: "k1" },
        { index: 1, input: "bye", passed: true, flaky: false, failures: [], caseId: "k2" },
      ],
    };
    expect([...knownFailing(run, 6)]).toEqual(["k1"]);
    expect(knownFailing(run, 5).size).toBe(0);
    expect(knownFailing({ ...run, status: "running" }, 6).size).toBe(0);
    expect(knownFailing(null, 6).size).toBe(0);
  });
});

describe("Feedback statuses", () => {
  const props = (items: FeedbackItem[]): FeedbackListProps => ({
    items,
    hasMemory: false,
    template: "chat",
    editor: null,
    busyId: null,
    onAccept: noop,
    onEditorText: noop,
    onSaveCase: noop,
    onCancelEditor: noop,
    onDismiss: noop,
    onRelabel: noop,
    onSort: noop,
    onSavePreference: noop,
  });

  it("shows the server's status text for proposed, live and reverted items", () => {
    const h = renderToStaticMarkup(
      createElement(
        FeedbackList,
        props([
          fb({ id: "a", status: "proposed", statusText: "In v6 (proposed)" }),
          fb({ id: "b", status: "live", statusText: "Live in v6" }),
          fb({ id: "c", status: "reverted", statusText: "Reverted in v6" }),
        ]),
      ),
    );
    expect(h).toContain("In v6 (proposed)");
    expect(h).toContain("Live in v6");
    expect(h).toContain("Reverted in v6");
  });
});

describe("Improve panel actions", () => {
  it("stays busy until the reload after an action has finished", async () => {
    const busy: boolean[] = [];
    let finish!: () => void;
    const reloaded = new Promise<void>((r) => (finish = r));
    const done = runAction({
      call: async () => null,
      fallback: "x",
      setBusy: (b) => busy.push(b),
      setError: () => {},
      onImprovement: () => {},
      reload: () => reloaded,
    });
    await new Promise((r) => setTimeout(r, 0));
    expect(busy).toEqual([true]); // Approve stays off while the reload is in flight
    finish();
    await done;
    expect(busy).toEqual([true, false]);
  });

  it("reloads after a refusal, still busy, and shows its sentence", async () => {
    const busy: boolean[] = [];
    const errors: (string | null)[] = [];
    let reloads = 0;
    await runAction({
      call: async () => {
        throw new ApiError(409, "Approve or discard the proposal that's waiting first.");
      },
      fallback: "x",
      setBusy: (b) => busy.push(b),
      setError: (e) => errors.push(e),
      onImprovement: () => {},
      reload: async () => {
        expect(busy).toEqual([true]);
        reloads++;
      },
    });
    expect(reloads).toBe(1);
    expect(busy).toEqual([true, false]);
    expect(errors).toEqual([null, "Approve or discard the proposal that's waiting first."]);
  });

  it("reloads the Changes list when approving fails after the version was made", async () => {
    const shown: Changes[] = [];
    const fresh = { current: 6, live: null, versions: [], changes: [] } as Changes;
    const err = new ApiError(503, "The agent runtime isn't available right now.");
    await expect(
      approveAndRefresh(
        async () => {
          throw err;
        },
        async () => fresh,
        (c) => shown.push(c),
      ),
    ).rejects.toBe(err);
    expect(shown).toEqual([fresh]);
  });

  it("passes the Changes on when approving succeeds", async () => {
    const shown: Changes[] = [];
    const next = { current: 6, live: null, versions: [], changes: [] } as Changes;
    const reload = vi.fn();
    await approveAndRefresh(async () => next, reload, (c) => shown.push(c));
    expect(shown).toEqual([next]);
    expect(reload).not.toHaveBeenCalled();
  });

  it("reloads the panel when the current version changes (a revert closes its proposal)", () => {
    const changed = versionWatcher();
    expect(changed(undefined)).toBe(false); // the Changes list is still loading
    expect(changed(5)).toBe(false); // the first version seen: the panel loaded on mount
    expect(changed(5)).toBe(false);
    expect(changed(4)).toBe(true); // reverted
    expect(changed(4)).toBe(false);
    expect(changed(6)).toBe(true); // approved
    expect(changed(undefined)).toBe(false);
    expect(changed(6)).toBe(false);
  });
});
