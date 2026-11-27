import Link from "next/link";
import type { LucideIcon } from "lucide-react";

/** One capability on the agent Overview. Beyond Level 1 for now; the card opens its tab, which says so. */
export function CapabilityCard({
  href,
  icon: Icon,
  name,
  summary,
}: {
  href: string;
  icon: LucideIcon;
  name: string;
  summary: string;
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
      <span className="self-start rounded-full bg-surface-muted px-2.5 py-0.5 text-xs font-medium text-muted">
        Later level
      </span>
    </Link>
  );
}
