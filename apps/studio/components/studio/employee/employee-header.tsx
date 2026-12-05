"use client";

import { useState } from "react";
import Link from "next/link";
import { Pause, PencilLine, Play } from "lucide-react";
import { toast } from "sonner";
import { errorMessage } from "@/lib/api";
import type { Agent, ProjectAgent } from "@/lib/data";
import {
  PAUSED_BANNER,
  pauseEmployee,
  resumeEmployee,
  type EmployeeSummary,
} from "@/lib/employees";
import { Button } from "@/components/ui/button";
import { AgentTitle, BackToAgents } from "@/components/studio/agent-header";
import { StatusChip } from "@/components/studio/status-chip";
import { EmployeeBadge } from "@/components/studio/agent-row";

/** Shown under the header while the employee is paused. */
export function PausedBanner({ paused }: { paused: boolean }) {
  if (!paused) return null;
  return (
    <p role="status" className="rounded-card border border-border bg-surface-muted px-4 py-3 text-[15px] text-text">
      {PAUSED_BANNER}
    </p>
  );
}

/** What the header's change button says: a change being planned is reviewed in the builder. */
export const changeLabel = (project: ProjectAgent) =>
  project.draft.status === "prd" || project.draft.status === "conversing" ? "Review change" : "Change";

/** Pause or Resume, as the employee's status needs. */
export const toggleLabel = (e: Pick<EmployeeSummary, "status">) => (e.status === "paused" ? "Resume" : "Pause");

/** The header of an AI employee's workspace: active or paused, Pause/Resume and Change. */
export function EmployeeHeaderView({
  agent,
  project,
  employee,
  busy,
  onToggle,
}: {
  agent: Agent;
  project: ProjectAgent;
  employee: EmployeeSummary;
  busy: boolean;
  onToggle: () => void;
}) {
  const paused = employee.status === "paused";
  return (
    <div className="flex flex-col gap-4">
      <header className="flex flex-col gap-4 lg:flex-row lg:items-start lg:justify-between">
        <div className="flex min-w-0 items-start gap-3">
          <BackToAgents />
          <AgentTitle
            name={employee.name || agent.name}
            chip={
              <span className="flex shrink-0 items-center gap-2">
                <EmployeeBadge />
                <StatusChip status={paused ? "paused" : "active"} />
              </span>
            }
            description={project.draft.prd?.employee?.role.goals[0] ?? agent.description}
          />
        </div>
        <div className="flex shrink-0 flex-wrap items-center gap-2 pl-12 lg:pl-0">
          <Button variant="secondary" onClick={onToggle} disabled={busy}>
            {paused ? <Play aria-hidden="true" /> : <Pause aria-hidden="true" />} {toggleLabel(employee)}
          </Button>
          <Button variant="secondary" asChild>
            <Link href={`/agents/new/${project.draft.id}`}>
              <PencilLine aria-hidden="true" /> {changeLabel(project)}
            </Link>
          </Button>
        </div>
      </header>
      <PausedBanner paused={paused} />
    </div>
  );
}

export function EmployeeHeader({
  agent,
  project,
  employee,
  onChange,
}: {
  agent: Agent;
  project: ProjectAgent;
  employee: EmployeeSummary;
  onChange: (e: EmployeeSummary) => void;
}) {
  const [busy, setBusy] = useState(false);
  async function toggle() {
    setBusy(true);
    try {
      const next = await (employee.status === "paused" ? resumeEmployee : pauseEmployee)(employee.id);
      onChange({ ...employee, ...next });
      toast(next.status === "paused" ? "Paused. Its routines won't run." : "Resumed. Its routines run again.");
    } catch (e) {
      toast(errorMessage(e, "Couldn't change that — try again."));
    } finally {
      setBusy(false);
    }
  }
  return (
    <EmployeeHeaderView agent={agent} project={project} employee={employee} busy={busy} onToggle={() => void toggle()} />
  );
}
