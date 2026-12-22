import { afterEach, describe, expect, it, vi } from "vitest";
import { createElement, type ReactElement } from "react";
import { renderToStaticMarkup } from "react-dom/server";
import {
  ALLOWANCE_ERROR,
  getSharing,
  parseAllowance,
  setHelperAllowance,
  outsideNote,
  SHARE_NOTE_EMPLOYEE,
  shareDescription,
  type ProjectAgent,
  type Sharing,
} from "@/lib/data";
import {
  getHelperThread,
  HELPER_CHAT_NOTE,
  HELPER_THREAD_NOTE,
  listHelperThreads,
  loadEmployee,
  newHelperConversation,
  OWNER_APPROVES,
  pausedBannerText,
  PAUSED_BANNER,
  type EmployeeSummary,
} from "@/lib/employees";
import { askedWhile, type Approval } from "@/lib/approvals";
import { SharePanel } from "@/components/studio/share-dialog";
import { SharingActions } from "@/components/studio/agent-header";
import { EmployeeHeaderView } from "@/components/studio/employee/employee-header";
import { EmployeeThreadList, HelperChatFrame, threadEntries } from "@/components/studio/employee/employee-chat";
import { RoleView } from "@/components/studio/employee/role";
import { MessageView } from "@/components/studio/assistant/message-view";
import { RequestedBy } from "@/components/studio/approvals/approval-card";
import { SavedTestsView, hiddenNote } from "@/components/studio/saved-tests";
import type { Msg } from "@/lib/assistant";
import { TooltipProvider } from "@/components/ui/tooltip";

/** As the HTML has it: apostrophes escaped. */
const html = (t: string) => t.replace(/'/g, "&#x27;");

const mockFetch = (body: unknown, status = 200) => {
  const f = vi.fn(async () => new Response(status === 204 ? null : JSON.stringify(body), { status }));
  vi.stubGlobal("fetch", f);
  return f;
};
const call = (f: ReturnType<typeof mockFetch>, n = 0) => f.mock.calls[n] as unknown as [string, RequestInit];
const noop = () => {};
// eslint-disable-next-line @typescript-eslint/no-explicit-any
const render = (el: (p: any) => ReactElement | null, props: object) => renderToStaticMarkup(createElement(el, props));

afterEach(() => vi.unstubAllGlobals());

const sharing: Sharing = {
  collaborators: [{ userId: "usr_2", email: "bo@example.com", addedAt: "2026-12-14T10:00:00Z" }],
  links: [],
  helperAllowanceUsd: "5.00",
  helperAllowanceIsDefault: true,
  helperAllowanceDefaultUsd: "5.00",
  helpersSpentTodayUsd: "1.25",
};

const employee: EmployeeSummary = {
  id: "emp_1",
  agent_id: "prj_1",
  name: "Inbox helper",
  status: "active",
  chat_thread_id: null,
  busy: false,
};

const project = (role: "owner" | "collaborator") =>
  ({
    draft: {
      id: "prj_1",
      status: "ready",
      access: { role, ownerEmail: "ana@example.com" },
      prd: {
        employee: {
          role: { name: "Inbox helper", goals: ["Keep the inbox tidy"], instructions: "" },
          apps: [{ app: "gmail", actions: null }],
          routines: [{ key: "r1", name: "Morning sweep", kind: "schedule", cron: "0 8 * * *", timezone: "UTC" }],
          knowledgeBases: [],
          approvals: "Sending email",
        },
      },
    },
  }) as unknown as ProjectAgent;

describe("helper allowance", () => {
  it("takes blank as the default, and 0 to 1000 with at most two decimals", () => {
    expect(parseAllowance("")).toEqual({ value: null });
    expect(parseAllowance("   ")).toEqual({ value: null });
    expect(parseAllowance("7.5")).toEqual({ value: "7.5" });
    expect(parseAllowance("$7.50")).toEqual({ value: "7.50" });
    expect(parseAllowance("0")).toEqual({ value: "0" });
    expect(parseAllowance("1000")).toEqual({ value: "1000" });
    for (const bad of ["1000.01", "-1", "7.505", "abc", "1e3", "5,00"]) expect(parseAllowance(bad)).toEqual({ error: ALLOWANCE_ERROR });
    expect(ALLOWANCE_ERROR).toBe("The helper allowance must be between $0 and $1,000.");
  });

  it("puts the allowance, or null for the default", async () => {
    let f = mockFetch(sharing);
    await setHelperAllowance("prj_1", "7.50");
    expect(call(f)[0]).toBe("/api/projects/prj_1/sharing/allowance");
    expect(call(f)[1].method).toBe("PUT");
    expect(JSON.parse(call(f)[1].body as string)).toEqual({ helperAllowanceUsd: "7.50" });
    f = mockFetch(sharing);
    await setHelperAllowance("prj_1", null);
    expect(JSON.parse(call(f)[1].body as string)).toEqual({ helperAllowanceUsd: null });
    f = mockFetch(sharing);
    expect((await getSharing("prj_1")).helpersSpentTodayUsd).toBe("1.25");
  });

  const panel = (over: object = {}) =>
    render(SharePanel, {
      coeditors: { coeditors: [], outside: [{ user_id: "usr_9", email: "dee@other.com" }] },
      sharing,
      email: "",
      busy: false,
      error: null,
      employee: true,
      onEmail: noop,
      onAdd: noop,
      onRemoveCoeditor: noop,
      onRemove: noop,
      allowance: "",
      allowanceError: null,
      onAllowance: noop,
      onSaveAllowance: noop,
      ...over,
    });

  it("shows the allowance field with the default as its placeholder, and helpers' spend today", () => {
    const h = panel();
    expect(h).toContain("Daily helper allowance");
    expect(h).toContain('placeholder="$5.00"');
    expect(h).toContain("Helpers spent $1.25 today.");
    expect(h).toContain("Leave it blank for the default.");
  });

  it("shows the allowance error", () => {
    const h = panel({ allowance: "2000", allowanceError: ALLOWANCE_ERROR });
    expect(h).toContain(ALLOWANCE_ERROR);
    expect(h).toContain('value="2000"');
  });

  it("keeps helper mode and the allowance only for collaborators from outside", () => {
    const h = panel({ coeditors: { coeditors: [], outside: [] } });
    expect(h).not.toContain("Daily helper allowance");
    expect(h).not.toContain(SHARE_NOTE_EMPLOYEE);
    expect(panel()).toContain(SHARE_NOTE_EMPLOYEE.replace("'", "&#x27;"));
  });

  it("explains helper mode for an AI employee", () => {
    expect(SHARE_NOTE_EMPLOYEE).toBe(
      "Collaborators test this AI employee in their own conversation. It doesn't remember you there, and anything in your apps waits for your approval. Their costs stay on your account, up to the daily helper allowance.",
    );
    expect(outsideNote(true)).toBe(SHARE_NOTE_EMPLOYEE);
    expect(outsideNote(false)).toBe("They can test, change and improve this agent with you. Its costs stay on your account.");
    expect(shareDescription(true)).toBe("Share this AI employee with your organisation, and add colleagues who can change it with you.");
    expect(shareDescription(false)).toBe("Add colleagues from your organisation who can change this agent with you.");
  });
});

describe("employee header", () => {
  const header = (role: "owner" | "collaborator") =>
    renderToStaticMarkup(
      createElement(
        TooltipProvider,
        null,
        createElement(EmployeeHeaderView, {
          agent: { name: "Inbox helper", description: "" },
          project: project(role),
          employee,
          numbers: null,
          actions: createElement(SharingActions, { access: project(role).draft.access, onShare: noop, onLeave: noop }),
        }),
      ),
    );

  it("offers Share to the owner", () => {
    const h = header("owner");
    expect(h).toContain("Share");
    expect(h).not.toContain("Leave");
  });

  it("shows who shared it, and Leave, to a collaborator", () => {
    const h = header("collaborator");
    expect(h).toContain("Shared by ana@example.com");
    expect(h).toContain("Leave");
  });

  it("tells a collaborator a paused employee can't be tested", () => {
    expect(pausedBannerText(false)).toBe(PAUSED_BANNER);
    expect(pausedBannerText(true)).toBe("This AI employee is paused. Its owner can resume it.");
  });
});

describe("loading the employee", () => {
  it("reads the owner's list for the owner", async () => {
    const f = mockFetch({ employees: [employee] });
    expect((await loadEmployee("prj_1", false))?.id).toBe("emp_1");
    expect(call(f)[0]).toBe("/api/employees");
  });

  it("reads the shared employee by its project id for a collaborator", async () => {
    const f = mockFetch({ ...employee, routines: [], runs: [] });
    expect((await loadEmployee("prj_1", true))?.name).toBe("Inbox helper");
    expect(call(f)[0]).toBe("/api/employees/prj_1");
  });

  it("is null when it can't be read", async () => {
    mockFetch({ detail: "That wasn't found." }, 404);
    expect(await loadEmployee("prj_1", true)).toBeNull();
  });
});

describe("a collaborator's helper chat", () => {
  it("calls the helper thread routes", async () => {
    let f = mockFetch({ id: "thr_h", threadId: "thr_h", title: "", messages: [], job: null });
    expect((await getHelperThread("prj_1")).threadId).toBe("thr_h");
    expect(call(f)[0]).toBe("/api/employees/prj_1/helper-thread");
    f = mockFetch({ id: "thr_2" }, 201);
    expect(await newHelperConversation("prj_1")).toBe("thr_2");
    expect(call(f)[0]).toBe("/api/employees/prj_1/helper-thread/new");
    expect(call(f)[1].method).toBe("POST");
    f = mockFetch([{ threadId: "thr_h", helperEmail: "bo@example.com", updatedAt: "2026-12-15T10:00:00Z", archived: false }]);
    expect((await listHelperThreads("prj_1"))[0].helperEmail).toBe("bo@example.com");
    expect(call(f)[0]).toBe("/api/employees/prj_1/helper-threads");
  });

  it("shows their own conversation with New conversation, and nothing about memory", () => {
    const h = render(HelperChatFrame, { projectId: "prj_1", threadId: "thr_h", onNew: noop });
    expect(h).toContain(html(HELPER_CHAT_NOTE));
    expect(h).toContain("New conversation");
    expect(h).not.toContain("Forget what this chat taught");
    expect(h).toContain("Ask this agent to do something");
  });

  it("shows the approval card's own words instead of the owner's approval", () => {
    const msg: Msg = {
      id: "m1",
      role: "assistant",
      kind: "approval",
      body: { approval_id: "apr_1", text: OWNER_APPROVES },
      created_at: "2026-12-15T10:00:00Z",
    };
    const h = render(MessageView, { msg, all: [msg], ownerApproves: true });
    expect(h).toContain("Waiting for the owner to approve.");
    expect(h).not.toContain("Loading");
    // the owner still gets the real card (it loads by id)
    expect(render(MessageView, { msg, all: [msg] })).toContain("Loading");
  });
});

describe("the Role tab for a collaborator", () => {
  const role = (collaborator: boolean) =>
    render(RoleView, {
      projectId: "prj_1",
      name: "Inbox helper",
      plan: project("owner").draft.prd?.employee,
      change: "Change its role",
      paused: false,
      busy: false,
      onToggle: noop,
      routines: createElement("p", null, "ROUTINE CONTROLS"),
      accounts: { configured: true, connections: [] },
      rules: { text: null, version: null },
      collaborator,
    });

  it("keeps pause, routines editing and outside access for the owner", () => {
    const h = role(false);
    expect(h).toContain("Pause");
    expect(h).toContain("ROUTINE CONTROLS");
    expect(h).toContain("Outside access");
  });

  it("hides them from a collaborator, who still sees its routines", () => {
    const h = role(true);
    expect(h).not.toContain("Pause");
    expect(h).not.toContain("Resume");
    expect(h).not.toContain("ROUTINE CONTROLS");
    expect(h).not.toContain("Outside access");
    expect(h).toContain("Morning sweep");
    expect(h).toContain("Every day at 8:00 (UTC)");
    expect(h).toContain("Only the owner can turn routines on or run them.");
  });
});

describe("approvals", () => {
  it("names the collaborator who was testing", () => {
    expect(askedWhile("bo@example.com")).toBe("Asked while bo@example.com was testing");
    const a = { requestedByEmail: "bo@example.com" } as Approval;
    expect(render(RequestedBy, { approval: a })).toContain("Asked while bo@example.com was testing");
    expect(render(RequestedBy, { approval: { requestedByEmail: null } })).toBe("");
  });
});

describe("the owner's view of collaborators' test conversations", () => {
  const helpers = [
    { threadId: "thr_h", helperEmail: "bo@example.com", updatedAt: "2026-12-15T10:00:00Z", archived: false },
    { threadId: "thr_old", helperEmail: "cy@example.com", updatedAt: "2026-12-14T10:00:00Z", archived: true },
  ];

  it("lists them under their own heading, read-only", () => {
    const entries = threadEntries("thr_c", [], [], helpers);
    expect(entries.map((e) => e.id)).toEqual(["thr_c", "thr_h", "thr_old"]);
    expect(entries[1].helper).toBe(true);
    const h = render(EmployeeThreadList, { projectId: "prj_1", entries, current: "thr_h" });
    expect(h).toContain("Collaborators&#x27; test conversations");
    expect(h).toContain("bo@example.com");
    expect(h).toContain("cy@example.com");
    expect(h).toContain("Ended");
    expect(h).toContain("helper=1");
    expect(HELPER_THREAD_NOTE).toBe("This is a collaborator's test conversation. Only they can write in it.");
  });
});

describe("saved tests a collaborator can't see", () => {
  const view = (over: object = {}) =>
    render(SavedTestsView, {
      cases: [],
      unavailable: null,
      editor: null,
      error: null,
      versions: [],
      runVersion: null,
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
      employee: true,
      collaborator: true,
      ...over,
    });

  it("says how many of the owner's tests aren't shown", () => {
    expect(hiddenNote(1)).toBe("1 of the owner's tests isn't shown.");
    expect(hiddenNote(3)).toBe("3 of the owner's tests aren't shown.");
    expect(view({ hiddenCount: 3 })).toContain("3 of the owner&#x27;s tests aren&#x27;t shown.");
    expect(view({ hiddenCount: 0 })).not.toContain("tests aren");
  });

  it("draws a hidden case's result as pass or fail only", () => {
    const run = {
      id: "run_1",
      version: 2,
      status: "done",
      passed: 1,
      total: 2,
      error: null,
      results: [
        { caseId: "c1", index: 0, passed: true, live: true, candidate: true, regression: false, pool: "learn", hidden: true },
        { caseId: "c2", index: 1, passed: false, input: "hi", failures: ["Missing a greeting"], flaky: false },
      ],
    };
    const h = view({ run });
    expect(h).toContain("One of the owner&#x27;s tests");
    expect(h).toContain("Missing a greeting");
  });
});

describe("a collaborator's change to an AI employee", () => {
  it("shows that the owner puts it live instead of Approve", async () => {
    const { Actions } = await import("@/components/studio/prd-panel");
    const { OWNER_PUTS_LIVE } = await import("@/lib/employees");
    const theirs = renderToStaticMarkup(
      createElement(Actions, { onApprove: async () => true, onRequestChanges: () => {}, approvedBy: OWNER_PUTS_LIVE }),
    );
    expect(theirs).toContain(html(OWNER_PUTS_LIVE));
    expect(theirs).toContain("Request changes");
    expect(theirs).not.toContain(">Approve<");
    const owners = renderToStaticMarkup(createElement(Actions, { onApprove: async () => true, onRequestChanges: () => {} }));
    expect(owners).toContain(">Approve<");
    expect(owners).not.toContain(html(OWNER_PUTS_LIVE));
  });
});
