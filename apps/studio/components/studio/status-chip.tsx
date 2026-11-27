import { cn } from "@/lib/utils";

export type Status =
  | "connected"
  | "enabled"
  | "active"
  | "draft"
  | "processing"
  | "indexed"
  | "syncing"
  | "needs_attention"
  | "failed"
  | "paused"
  | "waiting"
  | "in_progress"
  | "completed";

const LABELS: Record<Status, string> = {
  connected: "Connected",
  enabled: "Enabled",
  active: "Active",
  draft: "Draft",
  processing: "Processing",
  indexed: "Indexed",
  syncing: "Syncing",
  needs_attention: "Needs attention",
  failed: "Failed",
  paused: "Paused",
  waiting: "Waiting",
  in_progress: "In progress",
  completed: "Completed",
};

type Tone = "success" | "warning" | "danger" | "muted";

const TONES: Record<Status, Tone> = {
  connected: "success",
  enabled: "success",
  active: "success",
  indexed: "success",
  completed: "success",
  needs_attention: "warning",
  processing: "warning",
  syncing: "warning",
  in_progress: "warning",
  failed: "danger",
  draft: "muted",
  paused: "muted",
  waiting: "muted",
};

const DOT: Record<Tone, string> = {
  success: "bg-success",
  warning: "bg-warning",
  danger: "bg-danger",
  muted: "bg-muted",
};

const BG: Record<Tone, string> = {
  success: "bg-[color-mix(in_srgb,var(--success)_12%,transparent)]",
  warning: "bg-[color-mix(in_srgb,var(--warning)_14%,transparent)]",
  danger: "bg-[color-mix(in_srgb,var(--danger)_12%,transparent)]",
  muted: "bg-surface-muted",
};

export function statusLabel(status: Status) {
  return LABELS[status];
}

export function StatusChip({
  status,
  label,
  className,
}: {
  status: Status;
  label?: string;
  className?: string;
}) {
  const tone = TONES[status];
  return (
    <span
      data-status={status}
      className={cn(
        "inline-flex items-center gap-1.5 rounded-full px-2.5 py-0.5 text-xs font-medium text-text",
        BG[tone],
        className,
      )}
    >
      <span aria-hidden="true" className={cn("size-1.5 rounded-full", DOT[tone])} />
      {label ?? LABELS[status]}
    </span>
  );
}
