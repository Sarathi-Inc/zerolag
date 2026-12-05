import type { ReactNode } from "react";
import Link from "next/link";
import { Bot } from "lucide-react";
import type { Agent, DraftStatus, ProjectSummary } from "@/lib/data";
import { EMPLOYEE_BADGE, type EmployeeSummary } from "@/lib/employees";
import { cn } from "@/lib/utils";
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

function Row({ href, name, chip, updatedAt }: { href: string; name: string; chip: ReactNode; updatedAt: string }) {
  return (
    <li>
      <Link
        href={href}
        className="flex items-center gap-3 rounded-card border border-border bg-surface px-4 py-3 transition-colors duration-150 hover:bg-surface-muted focus-visible:ring-2 focus-visible:ring-primary focus-visible:outline-none"
      >
        <span className="flex size-9 shrink-0 items-center justify-center rounded-input bg-primary-soft text-primary">
          <Bot className="size-[18px]" aria-hidden="true" />
        </span>
        <span className="min-w-0 flex-1">
          <span className="block truncate text-[15px] font-medium text-text">{name}</span>
          <span className="block truncate text-[13px] text-muted sm:hidden">Updated {relativeTime(updatedAt)}</span>
        </span>
        {chip}
        <span className="hidden w-28 shrink-0 text-right text-[13px] text-muted sm:block">{relativeTime(updatedAt)}</span>
      </Link>
    </li>
  );
}

export function AgentRow({ agent }: { agent: Agent }) {
  return (
    <Row href={`/agents/${agent.id}`} name={agent.name} chip={<StatusChip status={agent.status} />} updatedAt={agent.updatedAt} />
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

/** One of the person's projects: a ready agent opens its overview, anything else its conversation.
 *  An AI employee always opens its workspace, with its badge and active or paused. */
export function ProjectRow({ project, employee }: { project: ProjectSummary; employee?: EmployeeSummary | null }) {
  if (employee)
    return (
      <Row
        href={`/agents/${project.id}`}
        name={employee.name || project.title}
        chip={
          <span className="flex shrink-0 items-center gap-2">
            <EmployeeBadge />
            <StatusChip status={employee.status === "paused" ? "paused" : "active"} />
          </span>
        }
        updatedAt={project.updatedAt}
      />
    );
  return (
    <Row
      href={project.status === "ready" ? `/agents/${project.id}` : `/agents/new/${project.id}`}
      name={project.title}
      chip={
        project.deployment === "running" ? (
          <StatusChip status="active" label="Live" />
        ) : (
          <ProjectStatusChip status={project.status} />
        )
      }
      updatedAt={project.updatedAt}
    />
  );
}
