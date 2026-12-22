import type { ReactNode } from "react";
import Link from "next/link";
import { ChevronRight } from "lucide-react";
import { CAN_EDIT_BADGE, type DraftStatus, type ProjectSummary, type SharedProject } from "@/lib/data";
import { EMPLOYEE_BADGE } from "@/lib/employees";
import {
  EMPLOYEE_STATE_LABEL,
  canAskLine,
  deployedTeamsLine,
  inProgressHref,
  isLead,
  memberLine,
  memberOfLine,
  teamTag,
  initials,
  metaLine,
  runsAs,
  testsPass,
  testsText,
  versionText,
  weekText,
  type EmployeeRow,
  type EmployeeState,
} from "@/lib/roster";
import { cn } from "@/lib/utils";
import { MakeCopyButton } from "./make-copy";
import { StatusChip, type Status } from "./status-chip";

export function relativeTime(iso: string, now = Date.now()): string {
  const mins = Math.max(0, Math.round((now - new Date(iso).getTime()) / 60000));
  if (mins < 1) return "just now";
  if (mins < 60) return `${mins} min ago`;
  const hours = Math.round(mins / 60);
  if (hours < 24) return `${hours} hour${hours === 1 ? "" : "s"} ago`;
  const days = Math.round(hours / 24);
  return `${days} day${days === 1 ? "" : "s"} ago`;
}

/** The "AI employee" badge (the Agents list, an employee's header). */
export function EmployeeBadge({ className }: { className?: string }) {
  return (
    <span
      className={cn(
        "inline-flex h-6 shrink-0 items-center rounded-full bg-primary-soft px-2.5 text-xs font-medium text-primary-ink",
        className,
      )}
    >
      {EMPLOYEE_BADGE}
    </span>
  );
}

export type ProjectStatusLabel = "Draft" | "Approved" | "Building" | "Ready" | "Needs attention";

/** Level 1 project states as the lists show them. `approved` is a plan approved before builds existed. */
export const PROJECT_STATUS_LABEL: Record<DraftStatus, ProjectStatusLabel> = {
  conversing: "Draft",
  prd: "Draft",
  approved: "Approved",
  building: "Building",
  ready: "Ready",
  build_failed: "Needs attention",
};

const PROJECT_CHIP: Record<DraftStatus, Status> = {
  conversing: "draft",
  prd: "draft",
  approved: "completed",
  building: "in_progress",
  ready: "completed",
  build_failed: "needs_attention",
};

export function ProjectStatusChip({ status, className }: { status: DraftStatus; className?: string }) {
  return <StatusChip status={PROJECT_CHIP[status]} label={PROJECT_STATUS_LABEL[status]} className={className} />;
}

const GRID =
  "grid grid-cols-[minmax(0,1fr)_auto] items-center gap-x-3 gap-y-2 px-4 py-4 min-[900px]:grid-cols-[minmax(200px,2fr)_1.2fr_.9fr_.6fr_24px] min-[900px]:gap-4 min-[900px]:px-5 min-[900px]:py-3.5 min-[1120px]:grid-cols-[minmax(220px,2.2fr)_1.3fr_.9fr_.6fr_1fr_24px]";
const CELL = "hidden font-mono text-[12.5px] font-medium text-muted min-[900px]:block";
const WEEK_CELL = "hidden font-mono text-[12.5px] font-medium text-muted min-[1120px]:block";

/** A section's column heads (hidden on phones, where each row has one line of numbers). */
export function RosterHead({ second }: { second: string }) {
  return (
    <div
      aria-hidden="true"
      className={cn(
        GRID,
        "hidden border-b border-border py-[11px] font-mono text-[11.5px] font-bold tracking-[0.07em] text-ink-3 uppercase min-[900px]:grid min-[900px]:py-[11px]",
      )}
    >
      <span>Name</span>
      <span>{second}</span>
      <span>Saved tests</span>
      <span>Version</span>
      <span className="hidden min-[1120px]:block">This week</span>
      <span />
    </div>
  );
}

/** An agent's initials in a circle; `lg` in an AI employee's workspace header. */
export function Avatar({
  name,
  tone,
  size = "md",
}: {
  name: string;
  tone: "employee" | "lead" | "deployed";
  size?: "sm" | "md" | "lg";
}) {
  return (
    <span
      aria-hidden="true"
      className={cn(
        "grid shrink-0 place-items-center rounded-full font-bold",
        size === "lg" ? "size-14 text-[17px]" : size === "sm" ? "size-7 text-[11px]" : "size-10 text-[13px]",
        tone === "lead"
          ? "bg-primary text-surface"
          : tone === "employee"
            ? "bg-primary-soft text-primary-ink"
            : "bg-surface-muted text-text",
      )}
    >
      {initials(name)}
    </span>
  );
}

function RosterLink({
  href,
  name,
  sub,
  tone,
  status,
  project,
  kind,
  tag,
  extra,
  children,
}: {
  href: string;
  name: string;
  sub: string | undefined;
  tone: "employee" | "lead" | "deployed";
  status: ReactNode;
  project: ProjectSummary;
  kind: "employee" | "deployed";
  /** beside the name: a lead's "Team · 2" */
  tag?: string;
  /** a second small line: "Member of …", "Can ask 1 other", "member of 1 team" */
  extra?: string;
  /** nested under the row: a lead's members */
  children?: ReactNode;
}) {
  const tests = testsText(project);
  return (
    <li>
      <Link
        href={href}
        className={cn(
          GRID,
          "group transition-colors duration-150 hover:bg-surface-muted/60 focus-visible:ring-2 focus-visible:ring-primary focus-visible:outline-none focus-visible:ring-inset",
        )}
      >
        <span className="col-start-1 row-start-1 flex min-w-0 items-center gap-3 min-[900px]:col-auto min-[900px]:row-auto">
          <Avatar name={name} tone={tone} />
          <span className="min-w-0">
            <span className="flex min-w-0 items-center gap-2">
              <b className="truncate text-[14.5px] font-semibold text-text">{name}</b>
              {tag ? (
                <span className="inline-flex h-5 shrink-0 items-center rounded-full bg-primary-soft px-2 text-[11.5px] font-semibold text-primary-ink">
                  {tag}
                </span>
              ) : null}
            </span>
            {sub ? <small className="block truncate text-[12.5px] text-ink-3">{sub}</small> : null}
            {extra ? <small className="block truncate text-[12.5px] text-ink-3">{extra}</small> : null}
          </span>
        </span>
        <span className="col-start-1 row-start-2 flex min-w-0 flex-wrap items-center gap-1.5 min-[900px]:col-auto min-[900px]:row-auto">
          {status}
        </span>
        {/* the column heads are hidden from screen readers, so each number says what it is */}
        <span className={cn(CELL, tests && (testsPass(project) ? "text-success" : "text-warning"))}>
          <span className="sr-only">Saved tests: </span>
          {tests ?? "—"}
        </span>
        <span className={CELL}>
          <span className="sr-only">Version: </span>
          {versionText(project) ?? "—"}
        </span>
        <span className={WEEK_CELL}>
          <span className="sr-only">This week: </span>
          {weekText(project, kind)}
        </span>
        <span className="col-start-1 row-start-3 font-mono text-[12px] font-medium text-ink-3 min-[900px]:hidden">
          {metaLine(project, kind)}
        </span>
        <ChevronRight
          aria-hidden="true"
          className="col-start-2 row-span-3 row-start-1 size-4 text-ink-3 transition-transform duration-150 group-hover:translate-x-[3px] group-hover:text-text min-[900px]:col-auto min-[900px]:row-auto min-[900px]:row-span-1"
        />
      </Link>
      {children}
    </li>
  );
}

/** A lead's members under its row, joined to it by an indigo line; each opens that member. */
function TeamMembers({ row }: { row: EmployeeRow }) {
  return (
    <ul aria-label={`${row.employee.name || row.project.title}'s team`} className="ml-[38px] border-l-2 border-primary/35 pb-3 pl-4">
      {row.members.map((m) => (
        <li key={m.project_id} className="relative">
          <span aria-hidden="true" className="absolute top-1/2 -left-4 w-3 border-t-2 border-primary/35" />
          <Link
            href={`/agents/${m.project_id}`}
            className="flex min-w-0 items-center gap-2.5 rounded-[10px] px-2 py-1.5 text-[13px] text-muted transition-colors duration-150 hover:bg-surface-muted/60 hover:text-text focus-visible:ring-2 focus-visible:ring-primary focus-visible:outline-none"
          >
            <Avatar name={m.name} tone={m.kind === "employee" ? "employee" : "deployed"} size="sm" />
            <span className="truncate">{memberLine(m)}</span>
          </Link>
        </li>
      ))}
    </ul>
  );
}

const STATE_CHIP: Record<EmployeeState, Status> = {
  needs: "needs_attention",
  working: "active",
  paused: "paused",
  active: "completed",
};

/** The "New results" chip: it finished a job since the person last opened it. */
export function NewResultsChip() {
  return (
    <span className="inline-flex h-6 shrink-0 items-center rounded-full bg-primary-soft px-2.5 text-xs font-semibold text-primary-ink">
      New results
    </span>
  );
}

/** An AI employee: name and job, its state, saved tests, version and jobs this week. */
export function EmployeeRosterRow({ row }: { row: EmployeeRow }) {
  const { project, employee, state } = row;
  const lead = isLead(row);
  const extra = row.memberOf.length
    ? memberOfLine(row.memberOf)
    : !lead && row.canAsk
      ? canAskLine(row.canAsk)
      : undefined;
  return (
    <RosterLink
      href={`/agents/${project.id}`}
      name={employee.name || project.title}
      sub={project.job}
      tone={lead ? "lead" : "employee"}
      kind="employee"
      project={project}
      tag={lead && row.members.length ? teamTag(row.members.length) : undefined}
      extra={extra}
      status={
        <>
          <StatusChip status={STATE_CHIP[state]} label={EMPLOYEE_STATE_LABEL[state]} />
          {row.newResults ? <NewResultsChip /> : null}
        </>
      }
    >
      {lead && row.members.length ? <TeamMembers row={row} /> : null}
    </RosterLink>
  );
}

/** A deployed agent: how it is reached (API, MCP, A2A), saved tests, version, calls this week. */
export function DeployedRosterRow({ project, teams = 0 }: { project: ProjectSummary; teams?: number }) {
  const how = runsAs(project);
  return (
    <RosterLink
      href={`/agents/${project.id}`}
      name={project.title}
      sub={project.job}
      tone="deployed"
      kind="deployed"
      project={project}
      extra={teams ? deployedTeamsLine(teams) : undefined}
      status={
        Array.isArray(how) ? (
          <span className="flex flex-wrap gap-1">
            <span className="sr-only">Runs as </span>
            {how.map((h) => (
              <span
                key={h}
                className="rounded-md bg-surface-muted px-[7px] py-[5px] font-mono text-[11px] leading-none font-semibold text-muted"
              >
                {h}
              </span>
            ))}
          </span>
        ) : (
          <StatusChip
            status={project.deployment === "failed" ? "needs_attention" : project.deployment === "deploying" ? "in_progress" : "waiting"}
            label={how}
          />
        )
      }
    />
  );
}

/** A draft, a plan waiting for approval, or a build: opens its conversation. Quiet, one line. */
export function InProgressRow({ project }: { project: ProjectSummary }) {
  return (
    <li>
      <Link
        href={inProgressHref(project)}
        className="flex items-center gap-3 px-4 py-3 transition-colors duration-150 hover:bg-surface-muted/60 focus-visible:ring-2 focus-visible:ring-primary focus-visible:outline-none focus-visible:ring-inset min-[900px]:px-5"
      >
        <span className="min-w-0 flex-1">
          <span className="block truncate text-[14px] font-medium text-text">{project.title}</span>
          <span className="block truncate text-[12.5px] text-ink-3">Updated {relativeTime(project.updatedAt)}</span>
        </span>
        <ProjectStatusChip status={project.status} />
        <ChevronRight aria-hidden="true" className="size-4 shrink-0 text-ink-3" />
      </Link>
    </li>
  );
}

/** An agent someone shared with me: its name, who shared it and its state. Opens its workspace;
 *  Make a copy beside it (not for an outside collaborator: a copy would leave the organisation). */
export function SharedRosterRow({ project }: { project: SharedProject }) {
  return (
    <li className="flex items-center">
      <Link
        href={`/agents/${project.id}`}
        className="flex min-w-0 flex-1 items-center gap-3 px-4 py-3 transition-colors duration-150 hover:bg-surface-muted/60 focus-visible:ring-2 focus-visible:ring-primary focus-visible:outline-none focus-visible:ring-inset min-[900px]:px-5"
      >
        <Avatar name={project.title} tone={project.isEmployee ? "employee" : "deployed"} />
        <span className="min-w-0 flex-1">
          <span className="block truncate text-[14.5px] font-semibold text-text">{project.title}</span>
          <span className="block truncate text-[12.5px] text-ink-3">{`Shared by ${project.ownerEmail}`}</span>
        </span>
        {project.isEmployee ? <EmployeeBadge /> : null}
        {project.access === "edit" ? (
          <span className="inline-flex h-6 shrink-0 items-center rounded-full bg-surface-muted px-2.5 text-xs font-medium text-text">
            {CAN_EDIT_BADGE}
          </span>
        ) : null}
        <ProjectStatusChip status={project.status} />
        <ChevronRight aria-hidden="true" className="size-4 shrink-0 text-ink-3" />
      </Link>
      {project.access === "use" || project.access === "edit" ? (
        <div className="shrink-0 pr-4 min-[900px]:pr-5">
          <MakeCopyButton projectId={project.id} size="sm" />
        </div>
      ) : null}
    </li>
  );
}
