/** The AI employees list: AI employees (team leads with their members nested), deployed agents
 *  and what's in progress, its filters and the words each row shows. Rows come from
 *  `GET /api/projects` and `GET /api/employees`. */
import type { ProjectSummary } from "@/lib/data/types";
import { employeeFor, hasNewResults, type EmployeeSummary, type TeamMember } from "@/lib/employees";

export const ROSTER_FILTERS = ["All", "Needs you", "Working", "Teams", "Drafts"] as const;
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
  /** a lead's team members, nested under its row (empty unless it leads a team) */
  members: TeamMember[];
  /** the names of the leads whose teams it is on */
  memberOf: string[];
  /** how many agents it can ask */
  canAsk: number;
}

export interface Roster {
  employees: EmployeeRow[];
  /** built agents that run on their own (deployed or ready to deploy) */
  deployed: ProjectSummary[];
  /** for each deployed agent, how many teams it is a member of */
  deployedTeams: Record<string, number>;
  /** drafts, plans waiting for approval, builds running or failed */
  inProgress: ProjectSummary[];
}

export function employeeState(project: ProjectSummary, employee: EmployeeSummary): EmployeeState {
  if (project.needs_you) return "needs";
  if (employee.busy) return "working";
  if (employee.status === "paused") return "paused";
  return "active";
}

/** A team lead: an employee whose active plan has a team. */
export const isLead = (row: Pick<EmployeeRow, "employee">) => row.employee.team != null;

/** Splits the person's projects into the list's three sections, in the API's order, and links
 *  each team's lead to its members. */
export function buildRoster(
  projects: ProjectSummary[],
  employees: EmployeeSummary[],
  opened: Record<string, string> = {},
): Roster {
  const leadsOf = new Map<string, string[]>();
  for (const project of projects) {
    const lead = employeeFor(employees, project.id);
    for (const m of lead?.team?.members ?? []) {
      leadsOf.set(m.project_id, [...(leadsOf.get(m.project_id) ?? []), lead!.name || project.title]);
    }
  }
  const roster: Roster = { employees: [], deployed: [], deployedTeams: {}, inProgress: [] };
  for (const project of projects) {
    const employee = employeeFor(employees, project.id);
    if (employee)
      roster.employees.push({
        project,
        employee,
        state: employeeState(project, employee),
        newResults: hasNewResults(employee, opened[project.id]),
        members: employee.team?.members ?? [],
        memberOf: leadsOf.get(project.id) ?? [],
        canAsk: employee.can_ask_count ?? 0,
      });
    else if (project.status === "ready") {
      roster.deployed.push(project);
      roster.deployedTeams[project.id] = leadsOf.get(project.id)?.length ?? 0;
    } else roster.inProgress.push(project);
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
    // a lead's row also shows when one of its members' names matches
    if (!named(r.employee.name || r.project.title, r.project.job) && !r.members.some((m) => named(m.name)))
      return false;
    if (filter === "Needs you") return r.state === "needs";
    if (filter === "Working") return r.state === "working";
    if (filter === "Teams") return isLead(r) || r.memberOf.length > 0;
    return filter === "All";
  });
  const deployed = roster.deployed.filter((p) => {
    if (!named(p.title, p.job)) return false;
    if (filter === "Needs you") return deployedNeedsYou(p);
    if (filter === "Working") return p.deployment === "running";
    if (filter === "Teams") return (roster.deployedTeams[p.id] ?? 0) > 0;
    return filter === "All";
  });
  const inProgress = roster.inProgress.filter((p) => {
    if (!named(p.title, p.job)) return false;
    if (filter === "Needs you") return p.status === "build_failed";
    if (filter === "Working") return p.status === "building";
    if (filter === "Teams") return false;
    return true; // All and Drafts
  });
  return { employees, deployed, deployedTeams: roster.deployedTeams, inProgress };
}

export const rosterSize = (r: Roster) => r.employees.length + r.deployed.length + r.inProgress.length;

const plural = (n: number, one: string, many: string) => `${n.toLocaleString("en-GB")} ${n === 1 ? one : many}`;

/** A lead's tag: "Team · 3" (its shown members). */
export const teamTag = (n: number) => `Team · ${n}`;

/** A nested member: "Researcher · agent · deployed", "Writer · AI employee · active" or "· paused". */
export function memberLine(m: TeamMember): string {
  const kind = m.kind === "employee" ? "AI employee" : "agent";
  const state = m.kind === "employee" ? (m.ready ? "active" : "paused") : m.ready ? "deployed" : "not deployed";
  return `${m.name} · ${kind} · ${state}`;
}

/** An employee with Can ask members but no team: "Can ask 2 others". */
export const canAskLine = (n: number) => `Can ask ${plural(n, "other", "others")}`;

/** "Member of Sales lead", "Member of A and B", "Member of A, B and C". */
export function memberOfLine(names: string[]): string {
  const listed = names.length > 1 ? `${names.slice(0, -1).join(", ")} and ${names[names.length - 1]}` : (names[0] ?? "");
  return `Member of ${listed}`;
}

/** A deployed agent on teams: "member of 2 teams". */
export const deployedTeamsLine = (n: number) => `member of ${plural(n, "team", "teams")}`;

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
