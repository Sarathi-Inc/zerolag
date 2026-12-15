import { describe, expect, it, vi, afterEach } from "vitest";
import { createElement, isValidElement, type ReactElement, type ReactNode } from "react";
import { renderToStaticMarkup } from "react-dom/server";

vi.mock("next/link", () => ({
  default: ({ href, children, ...rest }: { href: string; children: ReactNode }) =>
    createElement("a", { href, ...rest }, children),
}));
vi.mock("next/navigation", () => ({ useRouter: () => ({ push: () => {} }) }));
vi.mock("sonner", () => ({ toast: () => {} }));
vi.mock("@/components/studio/approvals/approval-card", () => ({
  ApprovalCard: ({ id }: { id: string }) => createElement("div", { "data-approval": id }, "approval card"),
}));
vi.mock("@/components/studio/browser/run-detail", () => ({
  RunDetail: () => createElement("div", null, "browser run"),
}));
vi.mock("@/components/studio/agent-header", () => ({
  BackToAgents: () => createElement("a", { href: "/agents" }, "back"),
  AgentTitle: ({ name, chip, description }: { name: string; chip: ReactNode; description: string }) =>
    createElement("div", null, createElement("h1", null, name), chip, createElement("p", null, description)),
}));

import {
  EMPLOYEE_BADGE,
  PAUSED_BANNER,
  ROUTINE_THREAD_NOTE,
  canMessage,
  dividerName,
  isActiveEmployeePlan,
  lastRunText,
  pauseEmployee,
  resumeEmployee,
  routineSchedule,
  runAnchor,
  outsideHref,
  runHref,
  runRoutine,
  setRoutineEnabled,
  type EmployeeDetail,
  type EmployeeSummary,
  type Routine,
} from "@/lib/employees";
import { zoneToSet } from "@/lib/data/auth";
import type { Msg } from "@/lib/assistant";
import {
  AGENT_TABS,
  AgentTabs,
  EMPLOYEE_TABS,
  landingTab,
  overviewView,
  redirectFor,
  tabPath,
  tabsFor,
} from "@/components/studio/agent-tabs";
import { PAUSED_RUN_HINT, RoutineCard, RoutinesView } from "@/components/studio/employee/routines";
import {
  EmployeeHeaderView,
  PausedBanner,
  changeLabel,
  toggleLabel,
  type HeaderNumbers,
} from "@/components/studio/employee/employee-header";
import {
  EmployeeMessages,
  EmployeeThreadList,
  RoutineThreadFooter,
  threadEntries,
} from "@/components/studio/employee/employee-chat";
import { NO_RULES, RoleView, appActions, isBroken, rulesList, type RoleViewProps } from "@/components/studio/employee/role";
import { DeployedRosterRow, EmployeeRosterRow } from "@/components/studio/agent-row";
import { buildRoster } from "@/lib/roster";
import { TIMEZONE_HINT } from "@/components/studio/employee/timezone-setting";
import type { Agent, EmployeePlan, ProjectAgent } from "@/lib/data";

const html = (el: ReactElement) => renderToStaticMarkup(el);
/** Text as the markup escapes it. */
const esc = (t: string) => t.replaceAll("'", "&#x27;");

const routine = (over: Partial<Routine> = {}): Routine => ({
  id: "rtn_1",
  key: "weekly",
  name: "Weekly summary",
  kind: "schedule",
  enabled: true,
  next_run_at: null,
  last_run_at: null,
  last_outcome: null,
  last_job_id: null,
  thread_id: "thr_r1",
  cron: "0 8 * * 1",
  timezone: "Asia/Kolkata",
  ...over,
});

const employee = (over: Partial<EmployeeSummary> = {}): EmployeeSummary => ({
  id: "emp_1",
  agent_id: "prj_1",
  name: "Inbox helper",
  status: "active",
  chat_thread_id: "thr_chat",
  busy: false,
  ...over,
});

const plan: EmployeePlan = {
  role: { name: "Inbox helper", goals: ["Keep my inbox short"], instructions: "Summarise every Monday." },
  apps: [
    { app: "gmail", actions: null },
    { app: "google_drive", actions: ["upload_file"] },
  ],
  routines: [{ key: "weekly", name: "Weekly summary", kind: "schedule", cron: "0 8 * * 1", timezone: "UTC", instructions: "Summarise last week's mail." }],
  knowledgeBases: [],
  approvals: "Sending email waits for your approval.",
};

const msg = (id: string, kind: Msg["kind"], body: Record<string, unknown>, at: string, role: Msg["role"] = "assistant"): Msg => ({
  id,
  role,
  kind,
  body,
  created_at: at,
});

/** Every element in a rendered tree (function components without hooks are called). */
function walk(node: ReactNode, out: ReactElement[] = []): ReactElement[] {
  if (Array.isArray(node)) {
    node.forEach((n) => walk(n, out));
    return out;
  }
  if (!isValidElement(node)) return out;
  out.push(node);
  const props = node.props as { children?: ReactNode };
  walk(props.children, out);
  return out;
}

afterEach(() => vi.unstubAllGlobals());

function stubFetch(body: unknown = {}) {
  const fn = vi.fn(async () => new Response(JSON.stringify(body), { status: 200 }));
  vi.stubGlobal("fetch", fn);
  return fn;
}
const call = (fn: ReturnType<typeof stubFetch>, i = 0) => fn.mock.calls[i] as unknown as [string, RequestInit];

describe("a routine's timing in plain words", () => {
  it("says schedules with their zone and new mail with its check interval, never a cron line", () => {
    expect(routineSchedule(routine())).toBe("Every Monday at 8:00 (Asia/Kolkata time)");
    expect(routineSchedule(routine({ cron: "30 7 * * 1-5", timezone: "UTC" }))).toBe("Every weekday at 7:30 (UTC)");
    expect(routineSchedule(routine({ cron: "0 9 * * *", timezone: null }))).toBe("Every day at 9:00 (UTC)");
    expect(routineSchedule(routine({ kind: "new_mail", cron: null, check_every_minutes: 5 }))).toBe(
      "When new email arrives — checked every 5 minutes",
    );
    expect(routineSchedule(routine({ kind: "new_mail", cron: null, check_every_minutes: 1 }))).toBe(
      "When new email arrives — checked every minute",
    );
    const out = html(createElement(RoutineCard, { routine: routine(), paused: false, pending: false, onToggle: () => {}, onRun: () => {} }));
    expect(out).toContain("Every Monday at 8:00");
    expect(out).not.toContain("0 8 * * 1");
    expect(out).not.toContain("rtn_1");
  });
  it("puts the last run in words", () => {
    expect(lastRunText(routine())).toBe("Hasn't run yet.");
    const text = lastRunText(routine({ last_outcome: "Started a run.", last_run_at: "2026-12-07T02:30:00Z" }), "UTC");
    expect(text).toMatch(/^Started a run\. Mon 7 Dec, 02:30$/);
  });
});

describe("routine switch and Run now", () => {
  it("wires the switch and Run now to the routine", () => {
    const onToggle = vi.fn();
    const onRun = vi.fn();
    const tree = walk(RoutineCard({ routine: routine(), paused: false, pending: false, onToggle, onRun }));
    const sw = tree.find((e) => (e.props as { onCheckedChange?: unknown }).onCheckedChange) as ReactElement<{
      checked: boolean;
      onCheckedChange: (on: boolean) => void;
    }>;
    expect(sw.props.checked).toBe(true);
    sw.props.onCheckedChange(false);
    expect(onToggle).toHaveBeenCalledWith(false);
    const run = tree.find((e) => typeof (e.props as { onClick?: unknown }).onClick === "function") as ReactElement<{
      onClick: () => void;
      disabled: boolean;
    }>;
    expect(run.props.disabled).toBe(false);
    run.props.onClick();
    expect(onRun).toHaveBeenCalledOnce();
  });
  it("shows an off routine as off, and Run now is disabled while paused or busy", () => {
    const off = html(createElement(RoutineCard, { routine: routine({ enabled: false }), paused: false, pending: false, onToggle: () => {}, onRun: () => {} }));
    expect(off).toContain('aria-checked="false"');
    expect(off).toContain("Off");
    const paused = html(createElement(RoutineCard, { routine: routine(), paused: true, pending: false, onToggle: () => {}, onRun: () => {} }));
    expect(paused).toMatch(/<button[^>]*disabled[^>]*>.*Run now/);
    expect(paused).toContain(PAUSED_RUN_HINT);
    const busy = html(createElement(RoutineCard, { routine: routine(), paused: false, pending: true, onToggle: () => {}, onRun: () => {} }));
    expect(busy).toMatch(/<button[^>]*disabled[^>]*>.*Run now/);
  });
  it("calls the routine routes with the right bodies", async () => {
    let fn = stubFetch(routine({ enabled: false }));
    expect((await setRoutineEnabled("rtn_1", false)).enabled).toBe(false);
    expect(call(fn)[0]).toBe("/api/employees/routines/rtn_1/enabled");
    expect(call(fn)[1].method).toBe("POST");
    expect(JSON.parse(String(call(fn)[1].body))).toEqual({ enabled: false });
    fn = stubFetch({ job_id: "job_1", outcome: "Started a run." });
    expect((await runRoutine("rtn_1")).outcome).toBe("Started a run.");
    expect(call(fn)[0]).toBe("/api/employees/routines/rtn_1/run");
    fn = stubFetch(employee({ status: "paused" }));
    await pauseEmployee("emp_1");
    expect(call(fn)[0]).toBe("/api/employees/emp_1/pause");
    fn = stubFetch(employee());
    await resumeEmployee("emp_1");
    expect(call(fn)[0]).toBe("/api/employees/emp_1/resume");
  });
  it("lists each routine with its instructions; its runs stay in Work", () => {
    const detail: EmployeeDetail = { ...employee(), routines: [routine()], runs: [] };
    const out = html(createElement(RoutinesView, { detail, plan, pending: null, onToggle: () => {}, onRun: () => {} }));
    expect(out).toContain("Summarise last week&#x27;s mail.");
    expect(out).toContain("Run now");
    expect(out).not.toContain("Recent runs");
    expect(html(createElement(RoutinesView, { detail, plan, paused: true, pending: null, onToggle: () => {}, onRun: () => {} }))).toContain(PAUSED_RUN_HINT);
    expect(runHref("prj_1", { thread_id: "t", started_at: null })).toBe("/agents/prj_1?thread=t");
    expect(runHref("prj_1", { thread_id: "t", started_at: "2026-12-14T10:00:00Z", outside: true })).toBe(
      outsideHref("prj_1", "t"),
    );
  });
});

describe("the employee header", () => {
  const agent: Agent = { id: "prj_1", name: "Inbox helper", description: "d", status: "active", template: "employee", model: "", updatedAt: "2026-12-05T10:00:00Z" };
  const project = (status: ProjectAgent["draft"]["status"] = "ready") =>
    ({ draft: { id: "prj_1", status, prd: { template: "employee", employee: plan } }, build: null }) as unknown as ProjectAgent;
  const header = (e: EmployeeSummary, numbers: HeaderNumbers | null = null) =>
    html(createElement(EmployeeHeaderView, { agent, project: project(), employee: e, numbers }));

  it("shows the paused banner while paused", () => {
    const out = header(employee({ status: "paused" }));
    expect(out).toContain(esc(PAUSED_BANNER));
    expect(out).toContain("Paused");
    expect(out).toContain(EMPLOYEE_BADGE);
  });
  it("has no Pause, Resume or Change: they live in Role", () => {
    const out = header(employee());
    expect(out).not.toContain(esc(PAUSED_BANNER));
    expect(out).toContain(">Active<");
    expect(out).toContain("Keep my inbox short");
    expect(out).not.toMatch(/>\s*Pause</);
    expect(out).not.toContain("Resume");
    expect(out).not.toContain('href="/agents/new/prj_1"');
    expect(html(createElement(PausedBanner, { paused: false }))).toBe("");
  });
  it("links its saved tests and version to Learning", () => {
    const out = header(employee(), { version: 3, tests_passed: 4, tests_total: 5 });
    expect(out).toContain("4/5 tests");
    expect(out).toContain("v3");
    expect(out.match(/href="\/agents\/prj_1\/learning"/g)).toHaveLength(2);
    expect(header(employee(), { version: undefined, tests_passed: undefined, tests_total: undefined })).not.toContain("tests<");
  });
  it("offers Review change while a new plan waits", () => {
    expect(changeLabel(project("prd"))).toBe("Review change");
    expect(changeLabel(project("ready"))).toBe("Change its role");
    expect(toggleLabel({ status: "paused" })).toBe("Resume");
    expect(toggleLabel({ status: "active" })).toBe("Pause");
  });
});

describe("the employee view picks the chat by default", () => {
  it("opens on its chat, whatever tab was used last", () => {
    expect(overviewView(true)).toBe("chat");
    expect(overviewView(false)).toBe("landing");
    expect(EMPLOYEE_TABS[0]).toMatchObject({ slug: "overview", label: "Work", path: "" });
    expect(landingTab(true, "schedule")).toBe("overview");
    expect(landingTab(true, "runs")).toBe("overview");
  });
  it("opens another agent on Try, or the tab used last", () => {
    expect(landingTab(false, undefined)).toBe("try");
    expect(landingTab(false, "runs")).toBe("runs");
    expect(landingTab(false, "setup")).toBe("setup");
    // a tab remembered from before lands on its new home; an employee's tab is not a landing tab
    expect(landingTab(false, "test")).toBe("try");
    expect(landingTab(false, "activity")).toBe("runs");
    expect(landingTab(false, "changes")).toBe("learning");
    expect(landingTab(false, "knowledge")).toBe("setup");
    expect(landingTab(false, "role")).toBe("try");
    expect(landingTab(false, "overview")).toBe("try");
  });
  it("lists the chat first, then one thread per routine", () => {
    const entries = threadEntries("thr_chat", [routine(), routine({ id: "rtn_2", name: "New mail", thread_id: null })]);
    expect(entries.map((e) => e.label)).toEqual(["Chat", "Weekly summary"]);
    const out = html(createElement(EmployeeThreadList, { projectId: "prj_1", entries, current: "thr_chat" }));
    expect(out).toMatch(/aria-current="page"[^>]*>Chat</);
    expect(out).toContain("Routines");
  });
  it("lists recent tasks from outside after the routines, each with its key", () => {
    const outsideRun = {
      thread_id: "thr_out",
      routine_name: "From outside · Zapier",
      outside: true,
      title: "Sort the new leads",
    };
    const entries = threadEntries("thr_chat", [routine()], [
      { thread_id: "thr_r1", routine_name: "Weekly summary" },
      outsideRun,
      outsideRun,
    ]);
    expect(entries.map((e) => [e.label, e.from ?? null])).toEqual([
      ["Chat", null],
      ["Weekly summary", null],
      ["Sort the new leads", "From outside · Zapier"],
    ]);
    const out = html(createElement(EmployeeThreadList, { projectId: "prj_1", entries, current: "thr_out" }));
    expect(out).toContain("From outside");
    expect(out).toContain("From outside · Zapier");
    expect(out).toContain(`href="${outsideHref("prj_1", "thr_out").replace("&", "&amp;")}"`);
    expect(out).toMatch(/aria-current="page"[^>]*>Sort the new leads</);
  });
  it("only the chat thread takes messages", () => {
    expect(canMessage("thr_chat", "thr_chat")).toBe(true);
    expect(canMessage("thr_r1", "thr_chat")).toBe(false);
    expect(canMessage(null, "thr_chat")).toBe(false);
    const footer = html(createElement(RoutineThreadFooter, { job: null, onStop: () => {} }));
    expect(footer).toContain(esc(ROUTINE_THREAD_NOTE));
    expect(footer).not.toContain("<textarea");
    expect(footer).not.toContain("Stop");
    expect(html(createElement(RoutineThreadFooter, { job: { id: "j", status: "running" }, onStop: () => {} }))).toContain("Stop");
  });
  it("draws each run under a Routine divider, then its plan and result", () => {
    const messages = [
      msg("m1", "text", { text: "Routine: Weekly summary" }, "2026-12-07T02:30:00Z"),
      msg("m2", "plan", { steps: ["Read mail", "Summarise"] }, "2026-12-07T02:30:01Z"),
      msg("m3", "result", { text: "Here is the summary" }, "2026-12-07T02:31:00Z"),
      msg("m4", "text", { text: "Routine: Weekly summary" }, "2026-12-14T02:30:00Z"),
    ];
    expect(dividerName(messages[0])).toBe("Weekly summary");
    expect(dividerName(msg("u", "text", { text: "Routine: x" }, "2026-12-07T02:30:00Z", "user"))).toBeNull();
    expect(dividerName(messages[2])).toBeNull();
    const out = html(createElement(EmployeeMessages, { messages }));
    expect(out.match(/role="separator"/g)).toHaveLength(2);
    expect(out).toContain("Routine: Weekly summary");
    expect(out).toContain("Summarise");
    expect(out).toContain("Here is the summary");
    // A run's link lands on the divider that opened it.
    expect(runAnchor(messages, "2026-12-07T02:30:00.400Z")).toBe("m1");
    expect(runAnchor(messages, "2026-12-14T02:30:00Z")).toBe("m4");
    expect(runAnchor(messages, "2026-12-01T00:00:00Z")).toBeNull();
  });
});

describe("the Deploy tab is hidden for an employee", () => {
  it("has no Deploy tab, and a plain agent keeps it", () => {
    expect(tabsFor(true).some((t) => t.slug === "deploy")).toBe(false);
    expect(tabPath("deploy", true)).toBeNull();
    expect(tabsFor(false)).toBe(AGENT_TABS);
    expect(tabPath("deploy", false)).toBe("/deploy");
    const out = html(createElement(AgentTabs, { agentId: "prj_1", active: "overview", tabs: tabsFor(true) }));
    expect(out).not.toContain("Deploy");
    expect(out).not.toContain("Try");
    expect(out).toContain("Work");
    expect(out).toContain("Learning");
  });

  it("has Work, Role and Learning, and nothing else", () => {
    expect(tabsFor(true).map((t) => [t.label, t.path])).toEqual([
      ["Work", ""],
      ["Role", "/role"],
      ["Learning", "/learning"],
    ]);
    for (const old of ["schedule", "changes", "feedback"]) expect(tabsFor(true).some((t) => t.slug === old)).toBe(false);
    expect(tabsFor(true).some((t) => t.label === "Settings")).toBe(false);
  });

  it("gives a deployed agent Try, Runs, Learning, Setup and Deploy", () => {
    expect(tabsFor(false).map((t) => [t.label, t.path])).toEqual([
      ["Try", "/try"],
      ["Runs", "/runs"],
      ["Learning", "/learning"],
      ["Setup", "/setup"],
      ["Deploy", "/deploy"],
    ]);
  });
});

describe("old tab URLs keep working", () => {
  it("sends an AI employee's old tabs to their new homes", () => {
    expect(redirectFor("/agents/prj_1/schedule", "prj_1", true)).toBe("/agents/prj_1/role");
    expect(redirectFor("/agents/prj_1/permissions", "prj_1", true)).toBe("/agents/prj_1/role");
    expect(redirectFor("/agents/prj_1/changes", "prj_1", true)).toBe("/agents/prj_1/learning");
    expect(redirectFor("/agents/prj_1/feedback", "prj_1", true)).toBe("/agents/prj_1/learning");
    expect(redirectFor("/agents/prj_1/settings", "prj_1", true)).toBe("/settings");
    expect(redirectFor("/agents/prj_1/deploy", "prj_1", true)).toBe("/agents/prj_1");
    for (const t of ["try", "runs", "setup", "test", "activity", "versions", "knowledge", "tools", "memory"])
      expect(redirectFor(`/agents/prj_1/${t}`, "prj_1", true)).toBe("/agents/prj_1");
  });
  it("sends an agent's old tabs to their new homes", () => {
    const moved: [string, string][] = [
      ["test", "/try"],
      ["activity", "/runs"],
      ["versions", "/learning"],
      ["changes", "/learning"],
      ["feedback", "/learning"],
      ["knowledge", "/setup"],
      ["tools", "/setup"],
      ["memory", "/setup"],
      ["browser", "/setup"],
      ["skills", "/setup"],
      ["schedule", "/setup"],
    ];
    for (const [from, to] of moved) expect(redirectFor(`/agents/prj_1/${from}`, "prj_1", false)).toBe(`/agents/prj_1${to}`);
  });
  it("keeps an employee's own tabs, and an agent's", () => {
    for (const p of ["/agents/prj_1", "/agents/prj_1/role", "/agents/prj_1/learning"]) expect(redirectFor(p, "prj_1", true)).toBeNull();
    for (const t of ["", "/try", "/runs", "/learning", "/setup", "/deploy"]) expect(redirectFor(`/agents/prj_1${t}`, "prj_1", false)).toBeNull();
  });
  it("sends another agent away from an employee's tabs", () => {
    for (const t of ["role", "permissions", "settings"]) expect(redirectFor(`/agents/prj_1/${t}`, "prj_1", false)).toBe("/agents/prj_1/try");
  });
});

describe("role and the Agents list badge", () => {
  const roleProps = (over: Partial<RoleViewProps> = {}): RoleViewProps => ({
    projectId: "prj_1",
    name: "Inbox helper",
    plan: { ...plan, knowledgeBases: ["Handbook"] },
    change: "Change its role",
    paused: false,
    busy: false,
    onToggle: () => {},
    routines: createElement("p", null, "routine list"),
    accounts: {
      configured: true,
      connections: [
        { id: "c1", provider: "composio", app: "gmail", label: "work", status: "expired", has_secret: false, created_at: null },
      ],
    },
    rules: { text: "- Answer in one line.\n- Sign with the team name.", version: 3 },
    ...over,
  });
  it("shows its job, routines, apps, what it asks, its rules and knowledge", () => {
    const out = html(createElement(RoleView, roleProps()));
    for (const h of ["Its job", "Routines", "App accounts it uses", "Asks you first", "Rules it follows now", "Knowledge it reads"])
      expect(out).toContain(h);
    expect(out).toContain("Keep my inbox short");
    expect(out).toContain('href="/agents/new/prj_1"');
    expect(out).toContain("Change its role");
    expect(out).toMatch(/>\s*Pause<\/button>/);
    expect(out).toContain("routine list");
    expect(out).toContain("Sending email waits for your approval.");
    expect(out).toContain("Answer in one line.");
    expect(out).toContain("From v3.");
    expect(out).toContain('href="/agents/prj_1/learning"');
    expect(out).toContain("Handbook");
    expect(out).not.toContain("<textarea");
    expect(appActions(plan.apps[1])).toBe("Upload file");
  });
  it("links a broken sign-in and a missing account to Connections", () => {
    const out = html(createElement(RoleView, roleProps()));
    expect(out).toMatch(/href="\/connections"[^>]*>.*Needs reconnecting/);
    expect(out).toContain("Not connected"); // Google Drive has no account
    expect(out).toContain("Google Drive");
  });
  it("never shows the always-allowed list: it lives in Approvals", () => {
    const out = html(createElement(RoleView, roleProps()));
    expect(out).not.toContain("Always allowed");
    expect(out).not.toContain("data-agent=");
  });
  it("offers Resume while paused, and says when it has no learned rules", () => {
    const out = html(createElement(RoleView, roleProps({ paused: true, rules: { text: "", version: 1 } })));
    expect(out).toContain("Resume");
    expect(out).toContain(esc(NO_RULES));
    expect(rulesList("1. One\n* Two\n\n  - Three ")).toEqual(["One", "Two", "Three"]);
    expect(isBroken({ status: "error" })).toBe(true);
    expect(isBroken({ status: "active" })).toBe(false);
  });
  it("lists an AI employee with its job, state and numbers, and a deployed agent with how it runs", () => {
    const project = {
      id: "prj_1",
      title: "Inbox helper",
      status: "ready" as const,
      updatedAt: "2026-12-05T10:00:00Z",
      messageCount: 3,
      job: "Keeps my inbox short",
      version: 4,
      tests_passed: 5,
      tests_total: 6,
      runs_week: 3,
    };
    const [row] = buildRoster([project], [employee({ busy: true, last_result_at: "2026-12-05T10:00:00Z" })]).employees;
    const out = html(createElement(EmployeeRosterRow, { row }));
    expect(out).toContain("Inbox helper");
    expect(out).toContain("Keeps my inbox short");
    expect(out).toContain("Working");
    expect(out).toContain("New results");
    expect(out).toContain("5/6");
    expect(out).toContain("v4");
    expect(out).toContain("3 jobs");
    expect(out).toContain('href="/agents/prj_1"');
    // the column heads are hidden from screen readers: each number says what it is
    for (const label of ["Saved tests: ", "Version: ", "This week: "]) expect(out).toContain(`<span class="sr-only">${label}</span>`);

    const live = html(createElement(DeployedRosterRow, { project: { ...project, deployment: "running" as const } }));
    for (const how of ["API", "MCP", "A2A"]) expect(live).toContain(how);
    expect(live).toContain("3 calls");
    expect(html(createElement(DeployedRosterRow, { project }))).toContain("Not deployed");
  });
});

describe("time zone", () => {
  it("sets the browser's zone only while the account has none", () => {
    expect(zoneToSet({ timezone: null }, "Asia/Kolkata")).toBe("Asia/Kolkata");
    expect(zoneToSet({ timezone: "Europe/Paris" }, "Asia/Kolkata")).toBeNull();
    expect(zoneToSet({ timezone: null }, null)).toBeNull();
  });
  it("says the account zone only applies to new schedules", () => {
    expect(TIMEZONE_HINT).toBe(
      "New schedules use this time zone. To move an existing routine, ask for the change in its plan.",
    );
  });
  it("keeps an approved employee's plan open to a change in the builder", () => {
    expect(isActiveEmployeePlan({ status: "ready", prd: { template: "employee" } })).toBe(true);
    expect(isActiveEmployeePlan({ status: "ready", prd: { template: "chat" } })).toBe(false);
    expect(isActiveEmployeePlan({ status: "prd", prd: { template: "employee" } })).toBe(false);
  });
});
