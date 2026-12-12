"use client";

import { useEffect, useState } from "react";
import Link from "next/link";
import { listProjects, type Agent, type ProjectAgent, type ProjectSummary } from "@/lib/data";
import { PAUSED_BANNER, type EmployeeSummary } from "@/lib/employees";
import { testsPass, testsText, versionText } from "@/lib/roster";
import { cn } from "@/lib/utils";
import { AgentTitle, BackToAgents } from "@/components/studio/agent-header";
import { StatusChip } from "@/components/studio/status-chip";
import { Avatar, EmployeeBadge } from "@/components/studio/agent-row";

/** Shown under the header while the employee is paused. */
export function PausedBanner({ paused }: { paused: boolean }) {
  if (!paused) return null;
  return (
    <p role="status" className="rounded-card border border-border bg-surface-muted px-4 py-3 text-[15px] text-text">
      {PAUSED_BANNER}
    </p>
  );
}

/** What the Role tab's change button says: a change being planned is reviewed in the builder. */
export const changeLabel = (project: ProjectAgent) =>
  project.draft.status === "prd" || project.draft.status === "conversing" ? "Review change" : "Change its role";

/** Pause or Resume, as the employee's status needs. */
export const toggleLabel = (e: Pick<EmployeeSummary, "status">) => (e.status === "paused" ? "Resume" : "Pause");

/** The saved tests and live version an AI employee's header shows (from the Agents list's numbers). */
export type HeaderNumbers = Pick<ProjectSummary, "version" | "tests_passed" | "tests_total">;

const chipClass =
  "inline-flex h-6 shrink-0 items-center rounded-full px-2.5 font-mono text-xs font-semibold transition-colors duration-150 focus-visible:ring-2 focus-visible:ring-primary focus-visible:outline-none";

/** "x/y tests" and "vN", each linking to Learning; nothing before a version or a test run. */
export function NumberChips({ learningHref, numbers }: { learningHref: string; numbers: HeaderNumbers | null }) {
  if (!numbers) return null;
  const tests = testsText(numbers);
  const version = versionText(numbers);
  return (
    <>
      {tests ? (
        <Link
          href={learningHref}
          aria-label={`${numbers.tests_passed} of ${numbers.tests_total} saved tests pass. Open Learning`}
          className={cn(
            chipClass,
            testsPass(numbers)
              ? "bg-[color-mix(in_srgb,var(--success)_12%,transparent)] text-success"
              : "bg-[color-mix(in_srgb,var(--warning)_14%,transparent)] text-warning",
          )}
        >
          {tests} tests
        </Link>
      ) : null}
      {version ? (
        <Link
          href={learningHref}
          aria-label={`Version ${version.slice(1)}. Open Learning`}
          className={cn(chipClass, "bg-surface-muted text-text hover:bg-border")}
        >
          {version}
        </Link>
      ) : null}
    </>
  );
}

/** The header of an AI employee's workspace: avatar, name, role line, status and its numbers.
 *  Pause/Resume and Change live in its Role tab. */
export function EmployeeHeaderView({
  agent,
  project,
  employee,
  numbers,
}: {
  agent: Agent;
  project: ProjectAgent;
  employee: EmployeeSummary;
  numbers: HeaderNumbers | null;
}) {
  const paused = employee.status === "paused";
  const name = employee.name || agent.name;
  return (
    <div className="flex flex-col gap-4">
      <header className="flex min-w-0 items-start gap-3">
        <BackToAgents />
        <Avatar name={name} tone="employee" size="lg" />
        <AgentTitle
          name={name}
          chip={
            <span className="hidden shrink-0 items-center gap-2 sm:flex">
              <EmployeeBadge />
            </span>
          }
          description={project.draft.prd?.employee?.role.goals[0] ?? agent.description}
        />
      </header>
      <div className="flex flex-wrap items-center gap-2 pl-12 sm:pl-[116px]">
        <StatusChip status={paused ? "paused" : "active"} />
        <NumberChips learningHref={`/agents/${project.draft.id}/learning`} numbers={numbers} />
      </div>
      <PausedBanner paused={paused} />
    </div>
  );
}

export function EmployeeHeader({
  agent,
  project,
  employee,
}: {
  agent: Agent;
  project: ProjectAgent;
  employee: EmployeeSummary;
}) {
  const [numbers, setNumbers] = useState<HeaderNumbers | null>(null);
  const id = project.draft.id;
  // re-read when the layout refreshes the project (an approval or a revert changes the numbers)
  useEffect(() => {
    let live = true;
    listProjects().then(
      (all) => live && setNumbers(all.find((p) => p.id === id) ?? null),
      () => {},
    );
    return () => {
      live = false;
    };
  }, [id, project]);
  return <EmployeeHeaderView agent={agent} project={project} employee={employee} numbers={numbers} />;
}
