import { statusChip } from "@/lib/browser";
import { cn } from "@/lib/utils";

const DOT = { success: "bg-success", warning: "bg-warning", danger: "bg-danger", muted: "bg-muted" };

export function RunChip({ status }: { status: string }) {
  const { label, tone } = statusChip(status);
  return (
    <span
      data-status={status}
      className="inline-flex shrink-0 items-center gap-1.5 rounded-full bg-surface-muted px-2.5 py-0.5 text-xs font-medium text-text"
    >
      <span aria-hidden="true" className={cn("size-1.5 rounded-full", DOT[tone])} />
      {label}
    </span>
  );
}
