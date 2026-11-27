import type { ReactNode } from "react";
import Link from "next/link";
import { Bot } from "lucide-react";
import type { Agent, DraftStatus, ProjectSummary } from "@/lib/data";
import { StatusChip } from "./status-chip";

export function relativeTime(iso: string, now = Date.now()): string {
  const mins = Math.max(0, Math.round((now - new Date(iso).getTime()) / 60000));
  if (mins < 1) return "just now";
  if (mins < 60) return `${mins} min ago`;
  const hours = Math.round(mins / 60);
  if (hours < 24) return `${hours} hour${hours === 1 ? "" : "s"} ago`;
  const days = Math.round(hours / 24);
  return `${days} day${days === 1 ? "" : "s"} ago`;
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

/** Level 1 project states as the lists show them. */
export const PROJECT_STATUS_LABEL: Record<DraftStatus, "Draft" | "Approved"> = {
  conversing: "Draft",
  prd: "Draft",
  approved: "Approved",
};

/** One of the person's projects; opens its conversation. */
export function ProjectRow({ project }: { project: ProjectSummary }) {
  const approved = project.status === "approved";
  return (
    <Row
      href={`/agents/new/${project.id}`}
      name={project.title}
      chip={<StatusChip status={approved ? "completed" : "draft"} label={PROJECT_STATUS_LABEL[project.status]} />}
      updatedAt={project.updatedAt}
    />
  );
}
