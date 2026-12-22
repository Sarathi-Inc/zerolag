import { afterEach, describe, expect, it, vi } from "vitest";
import { createElement, type ReactElement } from "react";
import { renderToStaticMarkup } from "react-dom/server";
import {
  audienceBody,
  audienceOptions,
  currentAudience,
  getShares,
  knowledgeLine,
  LEVEL_LINE,
  needsConfirm,
  setShareAudience,
  withdrawShare,
  type FeedbackItem,
  type Shares,
} from "@/lib/data";
import {
  loadSharedUse,
  OWNER_ROUTINES_NOTE,
  RUN_FOR_ME,
  SHARED_AWAY,
  setMyRoutine,
  sharedBanner,
  type EmployeeDetail,
  type Routine,
} from "@/lib/employees";
import { AudiencePanel } from "@/components/studio/share-dialog";
import { SharedEmployeeFrame, SharedRoutinesView, WithdrawnView } from "@/components/studio/employee/shared-employee";
import { RoutinesView } from "@/components/studio/employee/routines";
import { SharedRosterRow } from "@/components/studio/agent-row";
import { FeedbackList, stepText, whoText, type FeedbackListProps } from "@/components/studio/project-feedback";
import { TooltipProvider } from "@/components/ui/tooltip";

// Make a copy moves to the copy once made
vi.mock("next/navigation", async (original) => ({ ...(await original<object>()), useRouter: () => ({ push: vi.fn() }) }));

/** As the HTML has it: apostrophes escaped. */
const html = (t: string) => t.replace(/'/g, "&#x27;");
// eslint-disable-next-line @typescript-eslint/no-explicit-any
const render = (el: (p: any) => ReactElement | null, props: object) =>
  renderToStaticMarkup(createElement(TooltipProvider, null, createElement(el, props)));
const noop = () => {};

type Reply = { status: number; body?: unknown };
function stubFetch(replies: Reply[]) {
  const f = vi.fn(async () => {
    const r = replies.shift() ?? { status: 200, body: {} };
    return new Response(r.status === 204 ? null : JSON.stringify(r.body ?? {}), { status: r.status });
  });
  vi.stubGlobal("fetch", f);
  return f;
}
const call = (f: ReturnType<typeof stubFetch>, n = 0) => f.mock.calls[n] as unknown as [string, RequestInit];
afterEach(() => vi.unstubAllGlobals());

const shares = (o: Partial<Shares> = {}): Shares => ({
  audiences: [
    { kind: "organisation", id: "org_1", name: "Acme" },
    { kind: "department", id: "dep_1", name: "Sales" },
  ],
  shares: [],
  knowledge: [],
  ownDocuments: false,
  ...o,
});

describe("Share dialog: who can use it", () => {
  it("offers Only you, the organisation and each department, with the level line", () => {
    const h = render(AudiencePanel, { shares: shares(), value: "only_me", busy: false, error: null, onChoose: noop });
    expect(h).toContain("Only you");
    expect(h).toContain("Everyone in Acme");
    expect(h).toContain("Sales");
    expect(h).toContain(html(LEVEL_LINE));
    expect(LEVEL_LINE).toBe("They can use it on their own apps. Only you can change it.");
    expect(audienceOptions(shares()).map((o) => o.label)).toEqual(["Only you", "Everyone in Acme", "Sales"]);
  });

  it("names the knowledge people will search through it", () => {
    expect(knowledgeLine([])).toBeNull();
    expect(knowledgeLine(["Price list"])).toBe("People you share with can search Price list through this AI employee.");
    expect(knowledgeLine(["A", "B", "C"])).toBe("People you share with can search A, B and C through this AI employee.");
    expect(knowledgeLine([], true)).toBe("People you share with can search its own documents through this AI employee.");
    expect(knowledgeLine(["Price list"], true)).toBe(
      "People you share with can search Price list and its own documents through this AI employee.",
    );
    const own = render(AudiencePanel, { shares: shares({ ownDocuments: true }), value: "only_me", busy: false, error: null, onChoose: noop });
    expect(own).toContain("People you share with can search its own documents through this AI employee.");
    const h = render(AudiencePanel, { shares: shares({ knowledge: ["Price list"] }), value: "only_me", busy: false, error: null, onChoose: noop });
    expect(h).toContain("People you share with can search Price list through this AI employee.");
  });

  it("says when a collection is narrower than the share", () => {
    const narrower = (names: string) => `People you share with can search ${names} through this AI employee, which is narrower than this share.`;
    const company = [{ name: "Handbook", group: "company" as const, department_id: null }];
    expect(knowledgeLine(["Handbook"], false, company, "organisation")).toBe(
      "People you share with can search Handbook through this AI employee.",
    );
    const personal = [...company, { name: "My notes", group: "personal" as const, department_id: null }];
    expect(knowledgeLine(["Handbook", "My notes"], false, personal, "organisation")).toBe(narrower("My notes"));
    expect(knowledgeLine(["Handbook", "My notes"], false, personal, "dep:d1")).toBe(narrower("My notes"));
    const dept = [...company, { name: "Price list", group: "department" as const, department_id: "d1" }];
    expect(knowledgeLine(["Handbook", "Price list"], false, dept, "organisation")).toBe(narrower("Price list"));
    expect(knowledgeLine(["Handbook", "Price list"], false, dept, "dep:d2")).toBe(narrower("Price list"));
    expect(knowledgeLine(["Handbook", "Price list"], false, dept, "dep:d1")).toBe(
      "People you share with can search Handbook and Price list through this AI employee.",
    );
    // nobody else reaches it yet: nothing is narrower
    expect(knowledgeLine(["Handbook", "My notes"], false, personal, "only_me")).toBe(
      "People you share with can search Handbook and My notes through this AI employee.",
    );
    const h = render(AudiencePanel, {
      shares: shares({ knowledge: ["My notes"], knowledgeLevels: [{ name: "My notes", group: "personal", department_id: null }] }),
      value: "organisation",
      busy: false,
      error: null,
      onChoose: noop,
    });
    expect(h).toContain(narrower("My notes"));
  });

  it("knows the current audience and asks before reaching more people", () => {
    expect(currentAudience(shares())).toBe("only_me");
    const org = shares({ shares: [{ id: "shr_1", audience_kind: "organisation", audience_id: "org_1", name: "Acme", level: "use" }] });
    expect(currentAudience(org)).toBe("organisation");
    const dep = shares({ shares: [{ id: "shr_2", audience_kind: "department", audience_id: "dep_1", name: "Sales", level: "use" }] });
    expect(currentAudience(dep)).toBe("dep:dep_1");
    expect(needsConfirm("only_me", "organisation")).toBe(true);
    expect(needsConfirm("dep:dep_1", "organisation")).toBe(true);
    expect(needsConfirm("organisation", "only_me")).toBe(false);
    expect(needsConfirm("organisation", "organisation")).toBe(false);
    expect(audienceBody("dep:dep_1")).toEqual({ department_id: "dep_1" });
    expect(audienceBody("organisation")).toBe("organisation");
  });

  it("calls the share routes", async () => {
    let f = stubFetch([{ status: 200, body: shares() }]);
    await getShares("prj_1");
    expect(call(f)[0]).toBe("/api/agents/prj_1/shares");
    f = stubFetch([{ status: 200, body: shares() }]);
    await setShareAudience("prj_1", "dep:dep_1");
    expect(call(f)[0]).toBe("/api/agents/prj_1/shares");
    expect(call(f)[1].method).toBe("PUT");
    expect(JSON.parse(call(f)[1].body as string)).toEqual({ audience: { department_id: "dep_1" } });
    f = stubFetch([{ status: 204 }]);
    await withdrawShare("shr_1");
    expect(call(f)[0]).toBe("/api/shares/shr_1");
    expect(call(f)[1].method).toBe("DELETE");
  });
});

const routine = (o: Partial<Routine> = {}): Routine => ({
  id: "rtn_1",
  key: "digest",
  name: "Morning digest",
  kind: "schedule",
  enabled: false,
  next_run_at: null,
  last_run_at: null,
  last_outcome: null,
  last_job_id: null,
  thread_id: null,
  cron: "0 8 * * 1",
  timezone: "UTC",
  ...o,
});
const detail = (o: Partial<EmployeeDetail> = {}): EmployeeDetail => ({
  id: "emp_1",
  agent_id: "prj_1",
  name: "Inbox helper",
  status: "active",
  chat_thread_id: null,
  busy: false,
  access: "use",
  owner_email: "priya@x.io",
  routines: [routine()],
  runs: [],
  ...o,
});

describe("A shared AI employee, for a person with use access", () => {
  it("shows who shared it, in their own apps", () => {
    expect(sharedBanner("priya@x.io")).toBe("Shared by priya@x.io. It works in your apps, with your approvals and your memory.");
    const h = render(SharedEmployeeFrame, { detail: detail(), chat: null, side: null });
    expect(h).toContain("Inbox helper");
    expect(h).toContain(sharedBanner("priya@x.io"));
    // and the person may make their own copy of it
    expect(h).not.toContain("Make a copy");
    expect(render(SharedEmployeeFrame, { detail: detail(), chat: null, side: null, projectId: "prj_1" })).toContain("Make a copy");
  });

  it("has no owner-only tabs", () => {
    const h = render(SharedEmployeeFrame, { detail: detail(), chat: null, side: null });
    for (const tab of ["Role", "Learning", "Setup", "Deploy", "Share"]) expect(h).not.toContain(`>${tab}<`);
    expect(h).not.toContain('role="tablist"');
  });

  it("each routine offers Run this for me", () => {
    expect(RUN_FOR_ME).toBe("Run this for me");
    const h = render(SharedRoutinesView, { routines: [routine(), routine({ id: "rtn_2", key: "b", name: "Weekly", enabled: true })], pending: null, onToggle: noop });
    expect(h.split(RUN_FOR_ME).length - 1).toBe(2);
    expect(h).toContain("Morning digest");
    expect(h).toContain("Every Monday at 8:00 (UTC)");
  });

  it("says when it is no longer shared", () => {
    expect(SHARED_AWAY).toBe("This AI employee isn't shared with you any more.");
    expect(render(WithdrawnView, {})).toContain(html(SHARED_AWAY));
  });

  it("loads the use view only when the project isn't the person's to open", async () => {
    stubFetch([{ status: 200, body: detail() }]);
    expect(await loadSharedUse("prj_1")).toEqual({ state: "use", detail: detail() });
    stubFetch([{ status: 409, body: { detail: SHARED_AWAY } }]);
    expect(await loadSharedUse("prj_1")).toEqual({ state: "withdrawn" });
    stubFetch([{ status: 404, body: { detail: "That wasn't found." } }]);
    expect(await loadSharedUse("prj_1")).toBeNull();
    stubFetch([{ status: 200, body: detail({ access: "owner" }) }]);
    expect(await loadSharedUse("prj_1")).toBeNull();
  });

  it("turns a routine on for the person", async () => {
    const f = stubFetch([{ status: 200, body: routine({ enabled: true }) }]);
    await setMyRoutine("prj_1", "digest", true);
    expect(call(f)[0]).toBe("/api/employees/prj_1/routines/digest/me");
    expect(call(f)[1].method).toBe("PUT");
    expect(JSON.parse(call(f)[1].body as string)).toEqual({ enabled: true });
  });

  it("is listed as shared with me", () => {
    const h = render(SharedRosterRow, {
      project: { id: "prj_1", title: "Inbox helper", status: "ready", updatedAt: "2026-12-19T10:00:00Z", messageCount: 0, ownerEmail: "priya@x.io", isEmployee: true, access: "use" },
    });
    expect(h).toContain("Shared by priya@x.io");
    expect(h).toContain('href="/agents/prj_1"');
  });
});

describe("The owner's side", () => {
  it("says people turn routines on for themselves", () => {
    expect(OWNER_ROUTINES_NOTE).toBe("People you've shared this with turn routines on for themselves.");
    const h = render(RoutinesView, { detail: { status: "active", routines: [routine()] }, pending: null, onToggle: noop, onRun: noop });
    expect(h).toContain(html(OWNER_ROUTINES_NOTE));
  });

  const userItem = (o: Partial<FeedbackItem> = {}): FeedbackItem => ({
    id: "f1",
    source: "user",
    runId: null,
    rating: "down",
    correction: "It sent the wrong file",
    input: null,
    output: null,
    history: [],
    hasUser: false,
    label: "fix",
    labelReason: null,
    duplicateOf: null,
    status: "received",
    statusText: "Received",
    statusNote: null,
    draft: null,
    caseId: null,
    createdAt: "2026-12-19T10:00:00Z",
    updatedAt: "2026-12-19T10:00:00Z",
    note: "From someone using your shared AI employee. Their messages and app data stay private.",
    step: { tool: "connections_call", app: "gmail", action: "GMAIL_SEND_EMAIL", status: "failed", error: "That step failed." },
    ...o,
  });
  const props = (items: FeedbackItem[]): FeedbackListProps => ({
    items,
    hasMemory: false,
    template: "employee",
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

  it("shows a user's feedback with the note and the step, and no run", () => {
    expect(stepText(userItem().step!)).toBe("gmail · GMAIL_SEND_EMAIL: That step failed.");
    expect(stepText({ tool: "web_search", app: null, action: null, status: "done", error: null })).toBe("web_search");
    expect(whoText(userItem())).toBe("Someone you shared it with");
    const h = renderToStaticMarkup(createElement(FeedbackList, props([userItem()])));
    expect(h).toContain(html("From someone using your shared AI employee. Their messages and app data stay private."));
    expect(h).toContain("gmail · GMAIL_SEND_EMAIL: That step failed.");
    expect(h).toContain("It sent the wrong file");
    expect(h).not.toContain("Conversation");
    expect(h).not.toContain("href=");
  });
});
