import { afterEach, describe, expect, it, vi } from "vitest";
import { createElement } from "react";
import { renderToStaticMarkup } from "react-dom/server";
import { approveImprovement, type Improvement, type Scorecard as Card } from "@/lib/data";
import { Scorecard, ruleText, warningsOf } from "@/components/studio/scorecard";
import { ImprovePanelView, approveWith, type ImprovePanelViewProps } from "@/components/studio/improve-panel";
import { triggerText } from "@/components/studio/project-changes";

const card = (o: Partial<Card> = {}): Card => ({
  pools: {
    learn: { passed: 4, total: 5, fixed: 2, broken: 0 },
    hidden: { passed: 5, total: 5, fixed: 0, broken: 0 },
    core: { passed: 3, total: 3, fixed: 0, broken: 0 },
  },
  score: { live: 3.84, candidate: 4.26 },
  cost: { live: 0.004, candidate: 0.0045 },
  seconds: { live: 1.21, candidate: 1.5 },
  anchors: { agreed: 4, judged: 4, ready: true },
  core: { ready: true },
  rules: { ops: 1, chars: 120 },
  failedRule: null,
  failed: [],
  ...o,
});

const html = (c: Card) => renderToStaticMarkup(createElement(Scorecard, { card: c }));

describe("Scorecard", () => {
  it("is a table with headers and every row", () => {
    const h = html(card());
    expect(h).toContain("<table");
    expect(h).toContain("<th");
    expect(h).toContain('scope="col"');
    for (const row of ["Tests from feedback", "Hidden tests", "Core tests", "Quality", "Cost per test", "Time per test", "Agrees with your ratings"]) {
      expect(h).toContain(row);
    }
    expect(h).toContain("4/5 passed · 2 fixed · 0 broken");
    expect(h).toContain("3.8 → 4.3");
    expect(h).toContain("$0.0040 → $0.0045");
    expect(h).toContain("1.2 s → 1.5 s");
    expect(h).toContain("4 of 4");
    expect(h).not.toContain("Didn&#x27;t pass");
  });

  it("says when there aren't enough ratings or measures yet", () => {
    const h = html(card({ anchors: { agreed: 1, judged: 1, ready: false }, score: { live: null, candidate: null } }));
    expect(h).toContain("Not enough ratings yet");
    expect(h).toContain("Not measured");
  });

  it("shows the failed rule in plain words", () => {
    const h = html(card({ failedRule: "core", failed: ["core", "gain"] }));
    expect(h).toContain("Didn&#x27;t pass: a core test failed");
    expect(ruleText("cost_time")).toBe(
      "it costs or takes over 20% more than the live version on tests both pass, or over twice as much overall",
    );
  });

  it("says when core tests fail on the live version too, as a warning", () => {
    const h = html(card({ core: { ready: true, failingLive: 1 }, failedRule: "core_live", failed: ["core_live"] }));
    expect(h).toContain("3/3 passed · 0 fixed · 0 broken · 1 fails on the live version too");
    expect(h).toContain("Didn&#x27;t pass: a core test fails on the live version too");
    expect(warningsOf(card({ failed: ["core_live"] }))).toEqual(["a core test fails on the live version too"]);
    expect(html(card())).not.toContain("live version too");
  });

  it("lists only the warnings the owner may accept", () => {
    expect(warningsOf(card({ failed: ["regression", "gain", "quality"] }))).toEqual([
      "it doesn't fix a failing test",
      "its replies score lower than the live version's",
    ]);
    expect(warningsOf(null)).toEqual([]);
  });
});

const imp = (o: Partial<Improvement> = {}): Improvement => ({
  id: "i1",
  status: "review",
  stage: null,
  attempt: 1,
  maxAttempts: 3,
  baseVersion: 5,
  proposedVersion: 6,
  sentence: "Greets people by name.",
  oldRules: "",
  newRules: "- Greet people by name.",
  diff: [{ op: "+", text: "- Greet people by name." }],
  livePassed: 4,
  liveTotal: 5,
  candidatePassed: 4,
  candidateTotal: 5,
  regressions: 0,
  results: [],
  feedback: [],
  error: null,
  canApprove: true,
  approveBlocked: null,
  canRetry: true,
  createdAt: null,
  finishedAt: null,
  trigger: "owner",
  gatePassed: false,
  gateRule: "gain",
  scorecard: card({ failedRule: "gain", failed: ["gain"] }),
  ...o,
});

const noop = () => {};
const view = (o: Partial<ImprovePanelViewProps> = {}) =>
  renderToStaticMarkup(
    createElement(ImprovePanelView, {
      latest: { improvement: imp(), waitingFixes: 0, suggest: false },
      sentence: "Greets people by name.",
      busy: false,
      error: null,
      onSentence: noop,
      onStart: noop,
      onApprove: noop,
      onRetry: noop,
      onDiscard: noop,
      ...o,
    }),
  );

afterEach(() => vi.unstubAllGlobals());

describe("Proposal with a scorecard", () => {
  it("shows the scorecard and the warnings with Approve anyway", () => {
    const h = view();
    expect(h).toContain("Agrees with your ratings");
    expect(h).toContain("This change has warnings:");
    expect(h).toContain("it doesn&#x27;t fix a failing test");
    expect(h).toContain("Approve anyway");
  });

  it("a proposal that passed the gate has a plain Approve", () => {
    const h = view({ latest: { improvement: imp({ gatePassed: true, gateRule: null, scorecard: card() }), waitingFixes: 0, suggest: false } });
    expect(h).not.toContain("This change has warnings:");
    expect(h).not.toContain("Approve anyway");
    expect(h).toContain(">Approve<");
  });

  it("Approve anyway sends acceptWarnings", async () => {
    const f = vi.fn(async () => new Response(JSON.stringify({ current: 6, live: null, versions: [], changes: [] }), { status: 200 }));
    vi.stubGlobal("fetch", f);
    await approveWith(approveImprovement, "p1", imp(), "Greets people by name.", true);
    const [, init] = f.mock.calls[0] as unknown as [string, RequestInit];
    expect(JSON.parse(init.body as string)).toEqual({ acceptWarnings: true });

    await approveWith(approveImprovement, "p1", imp(), "Says hi by name.", true);
    const [, init2] = f.mock.calls[1] as unknown as [string, RequestInit];
    expect(JSON.parse(init2.body as string)).toEqual({ sentence: "Says hi by name.", acceptWarnings: true });

    await approveWith(approveImprovement, "p1", imp(), "Greets people by name.");
    const [, init3] = f.mock.calls[2] as unknown as [string, RequestInit];
    expect(JSON.parse(init3.body as string)).toEqual({});
  });
});

describe("What started an improvement", () => {
  it("says who started it", () => {
    expect(triggerText("owner")).toBe("Started by you");
    expect(triggerText("fixes")).toBe("Started by itself: 3 or more fixes were waiting");
    expect(triggerText("weekly")).toBe("Started by itself: the weekly check found a test that broke");
    expect(triggerText("drift")).toBe("Started by itself: it was doing worse on real runs");
    expect(triggerText("tidy")).toBe("Started by itself: a rule nobody needed for 90 days");
  });
});
