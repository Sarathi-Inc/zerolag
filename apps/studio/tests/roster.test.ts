import { afterEach, beforeEach, describe, expect, it, vi } from "vitest";
import type { ProjectSummary } from "@/lib/data";
import {
  OPENED_KEY,
  countNewResults,
  hasNewResults,
  lastOpened,
  markOpened,
  type EmployeeSummary,
} from "@/lib/employees";
import {
  ROSTER_FILTERS,
  buildRoster,
  filterRoster,
  initials,
  metaLine,
  runsAs,
  testsText,
  weekText,
} from "@/lib/roster";

const project = (id: string, over: Partial<ProjectSummary> = {}): ProjectSummary => ({
  id,
  title: `Agent ${id}`,
  status: "ready",
  updatedAt: "2026-12-10T10:00:00Z",
  messageCount: 2,
  ...over,
});

const employee = (agentId: string, over: Partial<EmployeeSummary> = {}): EmployeeSummary => ({
  id: `emp_${agentId}`,
  agent_id: agentId,
  name: `Helper ${agentId}`,
  status: "active",
  chat_thread_id: null,
  busy: false,
  ...over,
});

describe("the Agents list's sections", () => {
  const projects = [
    project("e1", { needs_you: true }),
    project("e2"),
    project("e3"),
    project("d1", { deployment: "running" }),
    project("d2", { deployment: "failed" }),
    project("d3"),
    project("p1", { status: "conversing" }),
    project("p2", { status: "building" }),
    project("p3", { status: "build_failed" }),
  ];
  const employees = [employee("e1"), employee("e2", { busy: true }), employee("e3", { status: "paused" })];
  const roster = buildRoster(projects, employees);
  const ids = (r: ReturnType<typeof filterRoster>) => ({
    employees: r.employees.map((e) => e.project.id),
    deployed: r.deployed.map((p) => p.id),
    inProgress: r.inProgress.map((p) => p.id),
  });

  it("splits AI employees, built agents and what's in progress", () => {
    expect(ids(roster)).toEqual({
      employees: ["e1", "e2", "e3"],
      deployed: ["d1", "d2", "d3"],
      inProgress: ["p1", "p2", "p3"],
    });
    expect(roster.employees.map((e) => e.state)).toEqual(["needs", "working", "paused"]);
  });

  it("filters All · Needs you · Working · Drafts", () => {
    expect(ROSTER_FILTERS).toEqual(["All", "Needs you", "Working", "Drafts"]);
    expect(ids(filterRoster(roster, "Needs you"))).toEqual({ employees: ["e1"], deployed: ["d2"], inProgress: ["p3"] });
    expect(ids(filterRoster(roster, "Working"))).toEqual({ employees: ["e2"], deployed: ["d1"], inProgress: ["p2"] });
    expect(ids(filterRoster(roster, "Drafts"))).toEqual({ employees: [], deployed: [], inProgress: ["p1", "p2", "p3"] });
  });

  it("searches names and job lines", () => {
    const r = buildRoster([project("a", { title: "Mailer", job: "Sorts the inbox" }), project("b", { title: "Other" })], []);
    expect(filterRoster(r, "All", "inbox").deployed.map((p) => p.id)).toEqual(["a"]);
    expect(filterRoster(r, "All", "OTHER").deployed.map((p) => p.id)).toEqual(["b"]);
  });
});

describe("row words", () => {
  it("shows tests, version and this week, and nothing made up before a run", () => {
    const p = project("x", { tests_passed: 4, tests_total: 5, version: 2, runs_week: 1 });
    expect(testsText(p)).toBe("4/5");
    expect(testsText(project("y"))).toBeNull();
    expect(weekText(p, "employee")).toBe("1 job");
    expect(weekText({ runs_week: 1284 }, "deployed")).toBe("1,284 calls");
    expect(metaLine(p, "employee")).toBe("4/5 tests · v2 · 1 job this week");
    expect(metaLine(project("z"), "deployed")).toBe("0 calls this week");
  });

  it("says how a deployed agent runs", () => {
    expect(runsAs({ deployment: "running" })).toEqual(["API", "MCP", "A2A"]);
    expect(runsAs({ deployment: "none" })).toBe("Not deployed");
    expect(runsAs({})).toBe("Not deployed");
    expect(runsAs({ deployment: "failed" })).toBe("Deploy failed");
  });

  it("makes initials", () => {
    expect(initials("Inbox helper")).toBe("IH");
    expect(initials("bot")).toBe("B");
    expect(initials("  ")).toBe("·");
  });
});

class Mem {
  m = new Map<string, string>();
  getItem(k: string) {
    return this.m.get(k) ?? null;
  }
  setItem(k: string, v: string) {
    this.m.set(k, v);
  }
}

describe("new results", () => {
  beforeEach(() => vi.stubGlobal("window", { localStorage: new Mem() }));
  afterEach(() => vi.unstubAllGlobals());

  it("reads nothing when storage is blocked", () => {
    vi.stubGlobal("window", {
      localStorage: {
        getItem: () => {
          throw new Error("blocked");
        },
      },
    });
    expect(lastOpened()).toEqual({});
    expect(() => markOpened("prj_a")).not.toThrow();
  });

  it("marks an employee with results since it was last opened", () => {
    expect(hasNewResults({ last_result_at: null }, null)).toBe(false);
    expect(hasNewResults({ last_result_at: "2026-12-05T10:00:00Z" }, null)).toBe(true);
    expect(hasNewResults({ last_result_at: "2026-12-05T10:00:00Z" }, "2026-12-05T11:00:00Z")).toBe(false);
    expect(hasNewResults({ last_result_at: "2026-12-05T12:00:00Z" }, "2026-12-05T11:00:00Z")).toBe(true);
  });

  it("keeps one map of when each workspace was opened, and counts the rest", () => {
    expect(lastOpened()).toEqual({});
    markOpened("prj_a", new Date("2026-12-05T11:00:00Z"));
    markOpened("prj_b", new Date("2026-12-05T09:00:00Z"));
    expect(JSON.parse(window.localStorage.getItem(OPENED_KEY)!)).toEqual({
      prj_a: "2026-12-05T11:00:00.000Z",
      prj_b: "2026-12-05T09:00:00.000Z",
    });
    const all = [
      { agent_id: "prj_a", last_result_at: "2026-12-05T10:00:00Z" },
      { agent_id: "prj_b", last_result_at: "2026-12-05T10:00:00Z" },
      { agent_id: "prj_c", last_result_at: "2026-12-05T10:00:00Z" },
      { agent_id: "prj_d", last_result_at: null },
    ];
    expect(countNewResults(all)).toBe(2);
  });

  it("reads a broken map as empty", () => {
    window.localStorage.setItem(OPENED_KEY, "not json");
    expect(lastOpened()).toEqual({});
    window.localStorage.setItem(OPENED_KEY, "[1]");
    expect(lastOpened()).toEqual({});
  });
});
