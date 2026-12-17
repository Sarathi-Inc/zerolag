"use client";

import type { ReactNode } from "react";
import Link from "next/link";
import { Circle, CircleAlert, CircleCheck, CircleX, LoaderCircle, type LucideIcon } from "lucide-react";
import type { TeamBuild, TeamBuildStep, TeamMemberView } from "@/lib/data";
import { Button, buttonVariants } from "@/components/ui/button";
import { StatusChip, type Status } from "./status-chip";
import { cn } from "@/lib/utils";

/** A member drafted in a lead's team plan is approved with its team, on the lead's plan. */
export const teamMemberNote = (lead: string) =>
  `This agent is part of ${lead}'s team plan. Approve the team from ${lead}'s plan.`;

/**
 * What an approved plan shows besides a team lead's team panel: an AI employee's "active" note,
 * a single agent's build, or nothing. A team lead never shows the single build (it has none),
 * and its note waits until the team build is ready and the lead isn't building any more.
 */
export function approvedFooter({
  approved,
  employee,
  teamLead,
  teamBuild,
  status,
}: {
  approved: boolean;
  employee: boolean;
  teamLead: boolean;
  /** the team build's status, null before it is loaded (or when there is none) */
  teamBuild: TeamBuild["status"] | null;
  status: string;
}): "employee-note" | "build" | null {
  if (!approved) return null;
  if (teamLead) return teamBuild === "ready" && status !== "building" ? "employee-note" : null;
  return employee ? "employee-note" : "build";
}

export const TEAM_STARTING = "Starting the team build…";
export const TEAM_BUILDING = "Building the team";
export const TEAM_BUILDING_BODY = "New members are built one after another, then the lead starts.";
export const TEAM_FAILED_TITLE = "The team needs attention";
export const TEAM_FAILED_BODY = "The team build didn't finish.";
export const TEAM_RETRY_NOTE = "Members built so far are kept; Try again continues from the one that failed.";
export const TEAM_READY_TITLE = "The team is ready.";
/** A member the lead can't ask until it is deployed (a built chat or io agent). */
export const DEPLOY_HINT = "Deploy it so the lead can ask it.";

const STEP_ICON: Record<TeamBuildStep["status"], { icon: LucideIcon; className: string }> = {
  waiting: { icon: Circle, className: "text-muted" },
  running: { icon: LoaderCircle, className: "text-primary motion-safe:animate-spin" },
  done: { icon: CircleCheck, className: "text-success" },
  failed: { icon: CircleX, className: "text-danger" },
};

const STEP_CHIP: Record<TeamBuildStep["status"], { status: Status; label: string }> = {
  waiting: { status: "waiting", label: "Waiting" },
  running: { status: "in_progress", label: "Building" },
  done: { status: "completed", label: "Done" },
  failed: { status: "failed", label: "Failed" },
};

/** What a step does, in plain words: "Builds", "Starts" (an employee) or "One of yours". */
export function stepAction(step: TeamBuildStep): string {
  if (step.action === "reuse") return "One of your agents, as it is";
  if (step.action === "activate") return "A new AI employee: starts without a build";
  return "A new agent: built and checked";
}

/** Members a deploy would let the lead ask: chat and io agents that aren't deployed. */
export function needsDeploy(team: TeamMemberView[] | null | undefined): TeamMemberView[] {
  return (team ?? []).filter(
    (m) => m.found && !m.ready && !!m.agentId && (m.template === "chat" || m.template === "io"),
  );
}

const joinNames = (names: string[]) =>
  names.length === 1 ? names[0] : `${names.slice(0, -1).join(", ")} and ${names[names.length - 1]}`;

/** The server's NEEDS_DEPLOY sentence: "Deploy {names} so {lead} can ask {it|them}." */
export const deploySentence = (names: string[], lead: string) =>
  `Deploy ${joinNames(names)} so ${lead} can ask ${names.length === 1 ? "it" : "them"}.`;

function Shell({ children }: { children: ReactNode }) {
  return (
    <section
      aria-label="Team build"
      className="rounded-card border border-border bg-surface p-4 motion-safe:animate-in motion-safe:fade-in-0 motion-safe:duration-200 sm:p-5"
    >
      {children}
    </section>
  );
}

function Title({ icon: Icon, tone, title, body }: { icon: LucideIcon; tone: string; title: string; body?: string }) {
  return (
    <div role="status" className="flex items-start gap-3">
      <Icon className={cn("mt-0.5 size-5 shrink-0", tone)} aria-hidden="true" />
      <div className="min-w-0">
        <h2 className="text-[15px] font-semibold text-text">{title}</h2>
        {body ? <p className="mt-0.5 text-[13px] text-muted">{body}</p> : null}
      </div>
    </div>
  );
}

function Steps({ steps }: { steps: TeamBuildStep[] }) {
  return (
    <ol aria-label="Team members" className="mt-4 flex flex-col gap-0.5 border-t border-border pt-3">
      {steps.map((s, i) => {
        const { icon: Icon, className } = STEP_ICON[s.status];
        const chip = STEP_CHIP[s.status];
        return (
          <li key={s.agentId ?? `${s.name}-${i}`} className="flex items-start gap-3 rounded-input py-2">
            <Icon className={cn("mt-0.5 size-4 shrink-0", className)} aria-hidden="true" />
            <div className="min-w-0 flex-1">
              <p className={cn("text-[15px]", s.status === "waiting" ? "text-muted" : "text-text")}>{s.name}</p>
              <p className="text-[13px] text-muted">{stepAction(s)}</p>
              {s.status === "failed" && s.error ? <p className="mt-0.5 text-[13px] text-text">{s.error}</p> : null}
            </div>
            <StatusChip status={chip.status} label={chip.label} className="shrink-0" />
          </li>
        );
      })}
    </ol>
  );
}

/**
 * A lead's team build, as the server reports it: each member's step while it runs; on failure
 * the sentence and Try again (built members stay); once ready, links to each new member and a
 * Deploy hint for the ones the lead can't ask yet.
 */
export function TeamBuildProgress({
  leadId,
  leadName,
  build,
  team,
  starting = false,
  onRetry,
  retrying,
}: {
  leadId: string;
  /** the lead's name (its plan's), for the deploy sentence */
  leadName: string;
  /** null while the first progress hasn't arrived */
  build: TeamBuild | null;
  /** the draft's team view: who is new, and who is ready to be asked */
  team?: TeamMemberView[] | null;
  starting?: boolean;
  onRetry: () => void;
  retrying: boolean;
}) {
  if (!build) {
    if (!starting) return null;
    return (
      <Shell>
        <Title icon={LoaderCircle} tone="text-primary motion-safe:animate-spin" title={TEAM_STARTING} body={TEAM_BUILDING_BODY} />
      </Shell>
    );
  }

  if (build.status === "failed") {
    const failed = build.steps.find((s) => s.status === "failed");
    return (
      <Shell>
        <Title
          icon={CircleAlert}
          tone="text-warning"
          title={TEAM_FAILED_TITLE}
          body={build.error ?? failed?.error ?? TEAM_FAILED_BODY}
        />
        <Steps steps={build.steps} />
        <p className="mt-4 text-[13px] text-muted">{TEAM_RETRY_NOTE}</p>
        <div className="mt-4 flex flex-col gap-2 border-t border-border pt-4 sm:flex-row">
          <Button className="w-full sm:w-fit" onClick={onRetry} disabled={retrying}>
            Try again
          </Button>
        </div>
      </Shell>
    );
  }

  if (build.status === "ready") {
    const created = build.steps.filter((s) => s.action !== "reuse" && s.agentId);
    const deploy = new Set(needsDeploy(team).map((m) => m.agentId));
    const waiting = build.steps.filter((s) => s.agentId && deploy.has(s.agentId));
    return (
      <Shell>
        <Title
          icon={CircleCheck}
          tone="text-success"
          title={TEAM_READY_TITLE}
          body={waiting.length ? deploySentence(waiting.map((s) => s.name), leadName) : undefined}
        />
        {created.length || waiting.length ? (
          <ul aria-label="New members" className="mt-4 flex flex-col divide-y divide-border border-t border-border">
            {[...created, ...waiting.filter((s) => s.action === "reuse")].map((s) => {
              const undeployed = !!s.agentId && deploy.has(s.agentId);
              return (
                <li key={s.agentId} className="flex flex-col gap-2 py-3 sm:flex-row sm:items-center">
                  <div className="min-w-0 flex-1">
                    <p className="text-[15px] text-text">{s.name}</p>
                    {undeployed ? <p className="text-[13px] text-muted">{DEPLOY_HINT}</p> : null}
                  </div>
                  <div className="flex gap-2">
                    {undeployed ? (
                      <Link href={`/agents/${s.agentId}/deploy`} className={cn(buttonVariants({ size: "sm" }))}>
                        Deploy
                      </Link>
                    ) : null}
                    <Link href={`/agents/${s.agentId}`} className={cn(buttonVariants({ variant: "secondary", size: "sm" }))}>
                      Open
                    </Link>
                  </div>
                </li>
              );
            })}
          </ul>
        ) : null}
        <div className="mt-4 flex flex-col gap-2 border-t border-border pt-4 sm:flex-row">
          <Link href={`/agents/${leadId}`} className={cn(buttonVariants(), "w-full sm:w-fit")}>
            Open the lead&rsquo;s workspace
          </Link>
        </div>
      </Shell>
    );
  }

  return (
    <Shell>
      <Title icon={LoaderCircle} tone="text-primary motion-safe:animate-spin" title={TEAM_BUILDING} body={TEAM_BUILDING_BODY} />
      <Steps steps={build.steps} />
    </Shell>
  );
}
