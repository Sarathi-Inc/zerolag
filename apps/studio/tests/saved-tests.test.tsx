import { describe, expect, it } from "vitest";
import { ApiError } from "@/lib/api";
import type { CaseRun } from "@/lib/data";
import { createElement } from "react";
import { renderToStaticMarkup } from "react-dom/server";

import {
  casesInPool,
  checksSummary,
  followRun,
  inputPreview,
  loadLatestRun,
  REMOVE_QUESTION,
  SavedTestsView,
  type SavedTestsViewProps,
} from "@/components/studio/saved-tests";

const noop = () => {};
const base: SavedTestsViewProps = {
  cases: [
    {
      id: "k1",
      source: "build",
      case: { example: 0, input: "Where is my order?", checks: [{ kind: "contains", value: "order" }, { kind: "judge", rubric: "polite" }] },
      createdAt: "2026-12-08T10:00:00Z",
      updatedAt: "2026-12-08T10:00:00Z",
    },
  ],
  unavailable: null,
  editor: null,
  error: null,
  versions: [
    { number: 2, kind: "build", summary: "b", createdAt: "2026-12-08T10:00:00Z", planVersion: 2, casesPassed: 1, casesTotal: 1 },
    { number: 1, kind: "build", summary: "a", createdAt: "2026-12-07T10:00:00Z", planVersion: 1, casesPassed: 1, casesTotal: 1 },
  ],
  runVersion: 2,
  run: null,
  running: false,
  onAdd: noop,
  onEdit: noop,
  onRemove: noop,
  onEditorText: noop,
  onSave: noop,
  onCancel: noop,
  onRunVersion: noop,
  onRun: noop,
};
const html = (over: Partial<SavedTestsViewProps> = {}) => renderToStaticMarkup(createElement(SavedTestsView, { ...base, ...over }));

describe("Saved tests", () => {
  it("lists cases with input, checks and source, and the actions", () => {
    const h = html();
    expect(h).toContain("Where is my order?");
    expect(h).toContain("2 checks: contains, judge");
    expect(h).toContain("build");
    expect(h).toContain("Edit");
    expect(h).toContain("Remove");
    expect(h).toContain("Add a test");
    expect(h).toContain("Run on v2");
  });

  it("previews a conversation by its last message and cuts long input", () => {
    expect(inputPreview({ input: [{ role: "user", content: "hi" }, { role: "user", content: "last" }] })).toBe("last");
    expect(inputPreview({ input: "x".repeat(150) })).toHaveLength(101);
    expect(checksSummary({ checks: [] })).toBe("No checks");
  });

  it("shows the server's validation sentence inline in the editor", () => {
    const h = html({ editor: { caseId: null, text: "{}", error: "Checks need a rubric." } });
    expect(h).toContain("Checks need a rubric.");
    expect(h).toContain('role="alert"');
    expect(h).toContain("Save test");
  });

  it("shows the 409 sentence in place of the section for agents without saved tests", () => {
    const h = html({ cases: null, unavailable: "Saved test sets are for chat and io agents." });
    expect(h).toContain("Saved test sets are for chat and io agents.");
    expect(h).not.toContain("Add a test");
  });

  it("renders run results: pass, fail with sentences, flaky", () => {
    const h = html({
      run: {
        id: "r1",
        version: 2,
        status: "done",
        passed: 2,
        total: 3,
        error: null,
        results: [
          { index: 0, input: "first", passed: true, flaky: false, failures: [] },
          { index: 1, input: "second", passed: false, flaky: false, failures: ["Judge: too curt"] },
          { index: 2, input: "third", passed: true, flaky: true, failures: [] },
        ],
      },
    });
    expect(h).toContain("v2: 2/3 passed");
    expect(h).toContain("Pass");
    expect(h).toContain("Fail");
    expect(h).toContain("Judge: too curt");
    expect(h).toContain("Flaky");
  });

  it("says a failed run's reason plainly", () => {
    const h = html({ run: { id: "r", version: 2, status: "failed", passed: 0, total: 0, results: [], error: "The judge couldn't be reached." } });
    expect(h).toContain("The judge couldn&#x27;t be reached.");
  });
});

describe("run results and polling", () => {
  it("renders a conversation input by its last message", () => {
    const h = html({
      run: {
        id: "r", version: 2, status: "done", passed: 1, total: 1, error: null,
        results: [{ index: 0, input: [{ role: "user", content: "hello" }, { role: "user", content: "last words" }], passed: true, flaky: false, failures: [] }],
      },
    });
    expect(h).toContain("last words");
  });

  const running: CaseRun = { id: "r", version: 2, status: "running", passed: 0, total: 0, results: [], error: null };
  const go = (get: () => Promise<CaseRun>) => {
    const out = { stops: [] as (string | null)[], runs: 0 };
    return followRun({ get, onRun: () => out.runs++, onStop: (m) => out.stops.push(m), isLive: () => true, sleep: async () => {} }).then(() => out);
  };

  it("stops with the API sentence on a 4xx, so the caller can clear the run", async () => {
    const out = await go(async () => {
      throw new ApiError(404, "No such test run.");
    });
    expect(out.stops).toEqual(["No such test run."]);
  });

  it("stops after 30 failures in a row with a plain message", async () => {
    let n = 0;
    const out = await go(async () => {
      n++;
      throw new Error("network");
    });
    expect(n).toBe(30);
    expect(out.stops[0]).toContain("lost track");
  });

  it("ends quietly when the run is done", async () => {
    let n = 0;
    const out = await go(async () => (++n < 3 ? running : { ...running, status: "done" }));
    expect(out.stops).toEqual([null]);
    expect(out.runs).toBe(3);
  });
});

describe("latest run and removal", () => {
  it("resumes the newest run, or nothing when there is none", async () => {
    const run: CaseRun = { id: "r", version: 2, status: "running", passed: 0, total: 0, results: [], error: null };
    expect(await loadLatestRun(async () => run)).toEqual(run);
    expect(
      await loadLatestRun(async () => {
        throw new ApiError(404, "No test runs yet for this agent.");
      }),
    ).toBeNull();
  });

  it("asks before removing a saved case", () => {
    expect(REMOVE_QUESTION).toBe("Remove this saved test case? It can't be restored.");
  });
});

describe("pools", () => {
  const pooled: SavedTestsViewProps["cases"] = [
    { ...base.cases![0], id: "a", pool: "learn", case: { example: 0, input: "learn me", checks: [] } },
    { ...base.cases![0], id: "b", pool: "hidden", case: { example: 0, input: "hide me", checks: [] } },
    { ...base.cases![0], id: "c", pool: "core", case: { example: 0, input: "core me", checks: [] } },
  ];

  it("labels each case with its pool; a hidden one says the improver never sees it", () => {
    const h = html({ cases: pooled });
    expect(h).toContain(">Learn<");
    expect(h).toContain(">Hidden<");
    expect(h).toContain(">Core<");
    expect(h).toContain("The improver never sees this test.");
    expect(h.match(/The improver never sees this test\./g)).toHaveLength(1);
  });

  it("filters by pool", () => {
    expect(casesInPool(pooled!, "all").map((c) => c.id)).toEqual(["a", "b", "c"]);
    expect(casesInPool(pooled!, "hidden").map((c) => c.id)).toEqual(["b"]);
    // an older case without a pool is a Learn case
    expect(casesInPool([{ ...base.cases![0], id: "x" }], "learn").map((c) => c.id)).toEqual(["x"]);
    const h = html({ cases: pooled, poolFilter: "core" });
    expect(h).toContain("core me");
    expect(h).not.toContain("learn me");
    expect(h).not.toContain("hide me");
    expect(h).toContain('aria-label="Show tests from"');
  });
});
