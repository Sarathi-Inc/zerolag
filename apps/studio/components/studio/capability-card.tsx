import Link from "next/link";
import type { LucideIcon } from "lucide-react";
import type { Status } from "@/lib/data";
import { StatusChip } from "./status-chip";

/** One capability summary on the agent Overview; the whole card opens its tab. */
export function CapabilityCard({
  href,
  icon: Icon,
  name,
  summary,
  status,
}: {
  href: string;
  icon: LucideIcon;
  name: string;
  summary: string;
  status: Status;
}) {
  return (
    <Link
      href={href}
      className="group flex min-w-0 flex-col gap-4 rounded-card border border-border bg-surface p-5 transition-colors duration-150 hover:border-primary/40 hover:bg-surface-muted focus-visible:ring-2 focus-visible:ring-primary focus-visible:outline-none"
    >
      <Icon className="size-6 text-primary" aria-hidden="true" />
      <span className="min-w-0">
        <span className="block text-[15px] font-semibold text-text">{name}</span>
        <span className="mt-0.5 block text-[13px] text-muted">{summary}</span>
      </span>
      <StatusChip status={status} className="self-start" />
    </Link>
  );
}
