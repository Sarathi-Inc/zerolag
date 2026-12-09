import { afterEach, describe, expect, it, vi } from "vitest";
import { createElement } from "react";
import { renderToStaticMarkup } from "react-dom/server";
import {
  canSavePreference,
  FeedbackList,
  StatusChips,
  type FeedbackListProps,
} from "@/components/studio/project-feedback";
import {
  acceptFeedback,
  dismissFeedback,
  listFeedback,
  relabelFeedback,
  savePreference,
  sortFeedback,
  type FeedbackItem,
} from "@/lib/data";

const item = (o: Partial<FeedbackItem> = {}): FeedbackItem => ({
  id: "f1",
  source: "caller",
  runId: "r1",
  rating: "down",
  correction: "Say hello first",
  input: "hi",
  output: "Yo",
  history: [{ role: "user", content: "earlier" }],
  userId: "user-secret-42",
  label: "fix",
  labelReason: "It missed the greeting",
  duplicateOf: null,
  status: "case_waiting",
  statusText: "Waiting for you to add it as a test case",
  statusNote: null,
  draft: { input: "hi", checks: [] },
  caseId: null,
  createdAt: "2026-12-09T10:00:00Z",
  updatedAt: "2026-12-09T10:00:00Z",
  ...o,
});
const noop = () => {};
const props = (items: FeedbackItem[], o: Partial<FeedbackListProps> = {}): FeedbackListProps => ({
  items,
  hasMemory: true,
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
  ...o,
});
const html = (items: FeedbackItem[], o: Partial<FeedbackListProps> = {}) => renderToStaticMarkup(createElement(FeedbackList, props(items, o)));

let calls: [string, RequestInit][] = [];
function stub() {
  calls = [];
  vi.stubGlobal(
    "fetch",
    vi.fn(async (u: string, init: RequestInit) => {
      calls.push([u, init]);
      return new Response(JSON.stringify(item()), { status: 200 });
    }),
  );
}
afterEach(() => vi.unstubAllGlobals());

describe("Feedback inbox", () => {
  it("renders who, rating, correction, answer, label, reason and status, never the user id", () => {
    const h = html([item()]);
    expect(h).toContain("A user");
    expect(h).toContain("Rated 👎");
    expect(h).toContain("Say hello first");
    expect(h).toContain("Yo");
    expect(h).toContain("Fix");
    expect(h).toContain("It missed the greeting");
    expect(h).toContain("Waiting for you to add it as a test case");
    expect(h).toContain("Conversation");
    expect(h).not.toContain("user-secret-42");
    expect(html([item({ source: "owner" })])).toContain("You");
  });

  it("shows the rating prominently on a thumbs-up item next to Add as test case", () => {
    const h = html([item({ rating: "up", correction: null })]);
    expect(h).toContain("Rated 👍");
    expect(h).toContain("Add as test case");
    expect(h).toContain("check before adding");
  });

  it("shows status chips with counts", () => {
    const counts = { received: 1, case_waiting: 2, case_added: 3, preference: 0, duplicate: 0, dismissed: 4 };
    const h = renderToStaticMarkup(createElement(StatusChips, { counts, active: null, onPick: noop }));
    expect(h).toContain("Waiting for you 2");
    expect(h).toContain("Dismissed 4");
    expect(h).toContain("All 10");
  });

  it("shows server errors inline in the case editor", () => {
    const h = html([item()], { editor: { itemId: "f1", text: "{}", error: "Checks need a rubric." } });
    expect(h).toContain("Checks need a rubric.");
    expect(h).toContain("Save test");
  });

  it("offers Save to their memory only to eligible items", () => {
    const pref = item({ label: "preference", status: "preference", draft: null });
    expect(html([pref])).toContain("Save to their memory");
    expect(html([pref], { hasMemory: false })).not.toContain("Save to their memory");
    expect(html([pref], { template: "io" })).not.toContain("Save to their memory");
    expect(html([item({ ...pref, source: "owner" })])).not.toContain("Save to their memory");
    expect(html([item()])).not.toContain("Save to their memory");
    expect(canSavePreference(pref, true, "chat")).toBe(true);
  });

  it("shows the server's status note, and hides Save once it says saved", () => {
    expect(html([item({ status: "dismissed", statusNote: "Not useful" })])).toContain("Not useful");
    const saved = item({ label: "preference", status: "preference", draft: null, statusNote: "Saved to their memory." });
    const h = html([saved]);
    expect(h).toContain("Saved to their memory.");
    expect(h).not.toContain("Save to their memory<");
    expect(canSavePreference(saved, true, "chat")).toBe(false);
  });

  it("calls the right routes for accept, dismiss, relabel, sort and save-preference", async () => {
    stub();
    await acceptFeedback("p", "f1", { input: "x" });
    await acceptFeedback("p", "f1");
    await dismissFeedback("p", "f1", "not useful");
    await dismissFeedback("p", "f1");
    await relabelFeedback("p", "f1", "preference");
    await sortFeedback("p", "f1");
    await savePreference("p", "f1");
    await listFeedback("p", { status: "case_waiting", cursor: "1.a" });
    const seen = calls.map(([u, i]) => `${i.method ?? "GET"} ${u} ${i.body ?? ""}`);
    expect(seen).toEqual([
      'POST /api/projects/p/feedback/f1/accept {"case":{"input":"x"}}',
      "POST /api/projects/p/feedback/f1/accept {}",
      'POST /api/projects/p/feedback/f1/dismiss {"reason":"not useful"}',
      "POST /api/projects/p/feedback/f1/dismiss {}",
      'POST /api/projects/p/feedback/f1/label {"label":"preference"}',
      "POST /api/projects/p/feedback/f1/sort {}",
      "POST /api/projects/p/feedback/f1/save-preference {}",
      "GET /api/projects/p/feedback?status=case_waiting&cursor=1.a ",
    ]);
  });
});
