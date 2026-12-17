import { afterEach, beforeEach, describe, expect, it, vi } from "vitest";
import type { ProjectSummary } from "@/lib/data";
import {
  OPENED_KEY,
  countNewResults,
  hasNewResults,
  lastOpened,
  markOpened,
  type EmployeeSummary,
  type TeamMember,
} from "@/lib/employees";
import {
  ROSTER_FILTERS,
  buildRoster,
  canAskLine,
  deployedTeamsLine,
  memberLine,
  memberOfLine,
  teamTag,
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

  it("filters All · Needs you · Working · Teams · Drafts", () => {
    expect(ROSTER_FILTERS).toEqual(["All", "Needs you", "Working", "Teams", "Drafts"]);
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

const member = (id: string, over: Partial<TeamMember> = {}): TeamMember => ({
  project_id: id,
  name: `Member ${id}`,
  kind: "agent",
  ready: true,
  ...over,
});

describe("teams in the list", () => {
  // lead1 leads e2 (an employee) and d1 (a deployed agent); lead2 leads lead1 and d1, so lead1
  // leads a team and is a member of another; e3 only has Can ask members.
  const projects = [
    project("lead1", { title: "Lead one" }),
    project("lead2", { title: "Lead two" }),
    project("e2"),
    project("e3"),
    project("d1"),
    project("d2"),
    project("p1", { status: "conversing" }),
  ];
  const employees = [
    employee("lead1", {
      name: "Sales lead",
      team: { members: [member("e2", { name: "Writer", kind: "employee" }), member("d1", { name: "Researcher" })] },
      can_ask_count: 2,
    }),
    employee("lead2", {
      name: "Boss",
      team: { members: [member("lead1", { name: "Sales lead", kind: "employee" }), member("d1", { name: "Researcher" })] },
      can_ask_count: 2,
    }),
    employee("e2", { name: "Writer", team: null, can_ask_count: 0 }),
    employee("e3", { name: "Asker", can_ask_count: 3 }),
  ];
  const roster = buildRoster(projects, employees);
  const row = (id: string) => roster.employees.find((r) => r.project.id === id)!;

  it("nests members under their lead and says who each one is a member of", () => {
    expect(row("lead1").members.map((m) => m.name)).toEqual(["Writer", "Researcher"]);
    expect(row("lead1").memberOf).toEqual(["Boss"]);
    expect(row("lead2").memberOf).toEqual([]);
    expect(row("e2").members).toEqual([]);
    expect(row("e2").memberOf).toEqual(["Sales lead"]);
    expect(row("e3").canAsk).toBe(3);
    expect(row("e3").members).toEqual([]);
    expect(row("e3").memberOf).toEqual([]);
  });

  it("counts the teams each deployed agent is in", () => {
    expect(roster.deployedTeams).toEqual({ d1: 2, d2: 0 });
    expect(filterRoster(roster, "All").deployedTeams).toEqual({ d1: 2, d2: 0 });
  });

  it("keeps leads and their members under Teams", () => {
    const r = filterRoster(roster, "Teams");
    expect(r.employees.map((e) => e.project.id)).toEqual(["lead1", "lead2", "e2"]);
    expect(r.deployed.map((p) => p.id)).toEqual(["d1"]);
    expect(r.inProgress).toEqual([]);
  });

  it("finds a member's lead by the member's name", () => {
    const r = filterRoster(roster, "All", "researcher");
    expect(r.employees.map((e) => e.project.id)).toEqual(["lead1", "lead2"]);
    expect(filterRoster(roster, "All", "writer").employees.map((e) => e.project.id)).toEqual(["lead1", "e2"]);
  });

  it("has nothing under Teams for an owner without teams", () => {
    const plain = buildRoster([project("a"), project("b")], [employee("a", { can_ask_count: 1 })]);
    expect(plain.employees[0].members).toEqual([]);
    expect(plain.employees[0].memberOf).toEqual([]);
    expect(plain.deployedTeams).toEqual({ b: 0 });
    const r = filterRoster(plain, "Teams");
    expect([r.employees, r.deployed, r.inProgress]).toEqual([[], [], []]);
  });

  it("reads an employee list from before teams", () => {
    const old = buildRoster([project("a")], [employee("a")]);
    expect(old.employees[0]).toMatchObject({ members: [], memberOf: [], canAsk: 0 });
  });

  it("shows only the members the API still has (a deleted one is left out)", () => {
    const r = buildRoster(
      [project("lead"), project("kept")],
      [employee("lead", { team: { members: [member("kept")] } })],
    );
    expect(r.employees[0].members.map((m) => m.project_id)).toEqual(["kept"]);
    expect(teamTag(r.employees[0].members.length)).toBe("Team · 1");
  });
});

describe("team words", () => {
  it("tags a lead", () => {
    expect(teamTag(1)).toBe("Team · 1");
    expect(teamTag(3)).toBe("Team · 3");
  });

  it("says who a member is and whether it can be asked", () => {
    expect(memberLine(member("a", { name: "Researcher" }))).toBe("Researcher · agent · deployed");
    expect(memberLine(member("a", { name: "Researcher", ready: false }))).toBe("Researcher · agent · not deployed");
    expect(memberLine(member("a", { name: "Writer", kind: "employee" }))).toBe("Writer · AI employee · deployed");
    expect(memberLine(member("a", { name: "Writer", kind: "employee", ready: false }))).toBe("Writer · AI employee · paused");
  });

  it("counts Can ask members", () => {
    expect(canAskLine(1)).toBe("Can ask 1 other");
    expect(canAskLine(2)).toBe("Can ask 2 others");
  });

  it("names the leads a member works for", () => {
    expect(memberOfLine(["Sales lead"])).toBe("Member of Sales lead");
    expect(memberOfLine(["Sales lead", "Boss"])).toBe("Member of Sales lead and Boss");
    expect(memberOfLine(["A", "B", "C"])).toBe("Member of A, B and C");
  });

  it("counts a deployed agent's teams", () => {
    expect(deployedTeamsLine(1)).toBe("member of 1 team");
    expect(deployedTeamsLine(2)).toBe("member of 2 teams");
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
