"use client";

import { useEffect, useState, type ReactNode } from "react";
import Link from "next/link";
import { canCopy, isCollaborator, listProjects, listSharedProjects, type Agent, type ProjectAgent, type ProjectSummary } from "@/lib/data";
import { pausedBannerText, type EmployeeSummary } from "@/lib/employees";
import { testsPass, testsText, versionText } from "@/lib/roster";
import { cn } from "@/lib/utils";
import { AgentTitle, BackToAgents, SharingActions, useLeave } from "@/components/studio/agent-header";
import { ConfirmDialog } from "@/components/studio/confirm-dialog";
import { MakeCopyButton } from "@/components/studio/make-copy";
import { ShareDialog } from "@/components/studio/share-dialog";
import { StatusChip } from "@/components/studio/status-chip";
import { Avatar, EmployeeBadge } from "@/components/studio/agent-row";

/** Shown under the header while the employee is paused (a collaborator can't test it then). */
export function PausedBanner({ paused, collaborator = false }: { paused: boolean; collaborator?: boolean }) {
  if (!paused) return null;
  return (
    <p role="status" className="rounded-card border border-border bg-surface-muted px-4 py-3 text-[15px] text-text">
      {pausedBannerText(collaborator)}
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

/** The header of an AI employee's workspace: avatar, name, role line, status and its numbers,
 *  with its sharing actions. Pause/Resume and Change live in its Role tab. */
export function EmployeeHeaderView({
  agent,
  project,
  employee,
  numbers,
  actions,
}: {
  agent: Pick<Agent, "name" | "description">;
  project: ProjectAgent;
  employee: EmployeeSummary;
  numbers: HeaderNumbers | null;
  /** Share for the owner; who shared it and Leave for a collaborator */
  actions?: ReactNode;
}) {
  const paused = employee.status === "paused";
  const name = employee.name || agent.name;
  return (
    <div className="flex flex-col gap-4">
      <header className="flex flex-col gap-4 lg:flex-row lg:items-start lg:justify-between">
        <div className="flex min-w-0 items-start gap-3">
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
        </div>
        {actions ? <div className="flex shrink-0 flex-wrap items-center gap-2 pl-12 lg:pl-0">{actions}</div> : null}
      </header>
      <div className="flex flex-wrap items-center gap-2 pl-12 sm:pl-[116px]">
        <StatusChip status={paused ? "paused" : "active"} />
        <NumberChips learningHref={`/agents/${project.draft.id}/learning`} numbers={numbers} />
      </div>
      <PausedBanner paused={paused} collaborator={isCollaborator(project.draft)} />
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
  const [sharing, setSharing] = useState(false);
  const id = project.draft.id;
  const access = project.draft.access;
  const collaborator = isCollaborator(project.draft);
  const name = employee.name || agent.name;
  const { leaving, setLeaving, leave } = useLeave(id, name, project.draft.access?.role);
  // re-read when the layout refreshes the project (an approval or a revert changes the numbers);
  // a collaborator finds it among the agents shared with them
  useEffect(() => {
    let live = true;
    (collaborator ? listSharedProjects() : listProjects()).then(
      (all) => live && setNumbers(all.find((p) => p.id === id) ?? null),
      () => {},
    );
    return () => {
      live = false;
    };
  }, [id, project, collaborator]);
  return (
    <>
      <EmployeeHeaderView
        agent={agent}
        project={project}
        employee={employee}
        numbers={numbers}
        actions={
          <>
            <SharingActions access={access} onShare={() => setSharing(true)} onLeave={() => setLeaving(true)} />
            {canCopy(access?.role ?? "owner") ? <MakeCopyButton projectId={id} /> : null}
          </>
        }
      />
      {collaborator ? (
        <ConfirmDialog
          open={leaving}
          onOpenChange={setLeaving}
          title={`Leave ${name}?`}
          description="You'll no longer see or test this AI employee. Its owner can invite you again."
          confirmLabel="Leave"
          destructive
          onConfirm={leave}
        />
      ) : (
        <ShareDialog projectId={id} title={name} open={sharing} onOpenChange={setSharing} employee />
      )}
    </>
  );
}
