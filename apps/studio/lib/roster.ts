/** The Agents list: AI employees, deployed agents and what's in progress, its filters and the
 *  words each row shows. Rows come from `GET /api/projects` and `GET /api/employees`. */
import type { ProjectSummary } from "@/lib/data/types";
import { employeeFor, hasNewResults, type EmployeeSummary } from "@/lib/employees";

export const ROSTER_FILTERS = ["All", "Needs you", "Working", "Drafts"] as const;
export type RosterFilter = (typeof ROSTER_FILTERS)[number];

/** An AI employee's state as its chip says it. */
export type EmployeeState = "needs" | "working" | "paused" | "active";

export const EMPLOYEE_STATE_LABEL: Record<EmployeeState, string> = {
  needs: "Needs you",
  working: "Working",
  paused: "Paused",
  active: "Active",
};

export interface EmployeeRow {
  project: ProjectSummary;
  employee: EmployeeSummary;
  state: EmployeeState;
  /** finished a job since the person last opened it */
  newResults: boolean;
}

export interface Roster {
  employees: EmployeeRow[];
  /** built agents that run on their own (deployed or ready to deploy) */
  deployed: ProjectSummary[];
  /** drafts, plans waiting for approval, builds running or failed */
  inProgress: ProjectSummary[];
}

export function employeeState(project: ProjectSummary, employee: EmployeeSummary): EmployeeState {
  if (project.needs_you) return "needs";
  if (employee.busy) return "working";
  if (employee.status === "paused") return "paused";
  return "active";
}

/** Splits the person's projects into the list's three sections, in the API's order. */
export function buildRoster(
  projects: ProjectSummary[],
  employees: EmployeeSummary[],
  opened: Record<string, string> = {},
): Roster {
  const roster: Roster = { employees: [], deployed: [], inProgress: [] };
  for (const project of projects) {
    const employee = employeeFor(employees, project.id);
    if (employee)
      roster.employees.push({
        project,
        employee,
        state: employeeState(project, employee),
        newResults: hasNewResults(employee, opened[project.id]),
      });
    else if (project.status === "ready") roster.deployed.push(project);
    else roster.inProgress.push(project);
  }
  return roster;
}

const deployedNeedsYou = (p: ProjectSummary) => !!p.needs_you || p.deployment === "failed";

/** The rows a filter keeps, and a search on the name (and job line). */
export function filterRoster(roster: Roster, filter: RosterFilter, query = ""): Roster {
  const q = query.trim().toLowerCase();
  const named = (name: string, job?: string) =>
    !q || name.toLowerCase().includes(q) || (job ?? "").toLowerCase().includes(q);
  const employees = roster.employees.filter((r) => {
    if (!named(r.employee.name || r.project.title, r.project.job)) return false;
    if (filter === "Needs you") return r.state === "needs";
    if (filter === "Working") return r.state === "working";
    return filter === "All";
  });
  const deployed = roster.deployed.filter((p) => {
    if (!named(p.title, p.job)) return false;
    if (filter === "Needs you") return deployedNeedsYou(p);
    if (filter === "Working") return p.deployment === "running";
    return filter === "All";
  });
  const inProgress = roster.inProgress.filter((p) => {
    if (!named(p.title, p.job)) return false;
    if (filter === "Needs you") return p.status === "build_failed";
    if (filter === "Working") return p.status === "building";
    return true; // All and Drafts
  });
  return { employees, deployed, inProgress };
}

export const rosterSize = (r: Roster) => r.employees.length + r.deployed.length + r.inProgress.length;

const plural = (n: number, one: string, many: string) => `${n.toLocaleString("en-GB")} ${n === 1 ? one : many}`;

/** "4/5" from the latest saved-test run, or null before one has run. */
export function testsText(p: Pick<ProjectSummary, "tests_passed" | "tests_total">): string | null {
  if (p.tests_total == null || p.tests_passed == null || p.tests_total === 0) return null;
  return `${p.tests_passed}/${p.tests_total}`;
}

export const testsPass = (p: Pick<ProjectSummary, "tests_passed" | "tests_total">) =>
  p.tests_total != null && p.tests_passed === p.tests_total;

export const versionText = (p: Pick<ProjectSummary, "version">) => (p.version != null ? `v${p.version}` : null);

/** This week's work: an AI employee's jobs, a deployed agent's calls. */
export function weekText(p: Pick<ProjectSummary, "runs_week">, kind: "employee" | "deployed"): string {
  const n = p.runs_week ?? 0;
  return kind === "employee" ? plural(n, "job", "jobs") : plural(n, "call", "calls");
}

/** The phone layout's one line under the name: "4/5 tests · v2 · 3 jobs this week". */
export function metaLine(p: ProjectSummary, kind: "employee" | "deployed"): string {
  const tests = testsText(p);
  return [tests ? `${tests} tests` : null, versionText(p), `${weekText(p, kind)} this week`]
    .filter(Boolean)
    .join(" · ");
}

/** How a deployed agent is reached when it runs; otherwise why it doesn't. */
export function runsAs(p: Pick<ProjectSummary, "deployment">): string[] | string {
  switch (p.deployment) {
    case "running":
      return ["API", "MCP", "A2A"];
    case "deploying":
      return "Deploying";
    case "failed":
      return "Deploy failed";
    case "stopped":
      return "Stopped";
    default:
      return "Not deployed";
  }
}

/** Where an in-progress project opens: its conversation, which shows the build too. */
export const inProgressHref = (p: Pick<ProjectSummary, "id">) => `/agents/new/${p.id}`;

/** Initials for a row's avatar ("Inbox helper" → "IH"). */
export function initials(name: string): string {
  const words = name.split(/\s+/).filter((w) => /[\p{L}\p{N}]/u.test(w));
  const letters = words.slice(0, 2).map((w) => [...w.replace(/^[^\p{L}\p{N}]+/u, "")][0] ?? "");
  return letters.join("").toUpperCase() || "·";
}
