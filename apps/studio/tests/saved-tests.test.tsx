import { describe, expect, it } from "vitest";
import { createElement } from "react";
import { renderToStaticMarkup } from "react-dom/server";

import {
  checksSummary,
  inputPreview,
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
