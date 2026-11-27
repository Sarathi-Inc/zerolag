"use client";

import { useId, useState } from "react";
import { Activity, CalendarClock, ChevronDown, CircleAlert, Globe, Plug } from "lucide-react";
import type { Run, RunKind } from "@/lib/data";
import { relativeTime } from "@/components/studio/agent-row";
import { StatusChip } from "@/components/studio/status-chip";
import { cn } from "@/lib/utils";

const ICONS = { run: Activity, tool: Plug, browser: Globe, schedule: CalendarClock, error: CircleAlert };
const KIND_LABEL: Record<RunKind, string> = {
  run: "Run", tool: "Tool", browser: "Browser", schedule: "Schedule", error: "Error",
};

export function formatDuration(ms: number): string {
  return ms < 1000 ? `${ms} ms` : `${(ms / 1000).toFixed(ms >= 10000 ? 0 : 1)} s`;
}

export function RunRow({ run }: { run: Run }) {
  const [open, setOpen] = useState(false);
  const panelId = useId();
  const Icon = ICONS[run.kind];
  return (
    <li>
      <button
        type="button"
        aria-expanded={open}
        aria-controls={panelId}
        onClick={() => setOpen((o) => !o)}
        className="flex w-full flex-wrap items-center gap-x-3 gap-y-2 p-4 text-left outline-none hover:bg-surface-muted focus-visible:ring-2 focus-visible:ring-primary focus-visible:ring-inset"
      >
        <span className="flex size-10 shrink-0 items-center justify-center rounded-input bg-primary-soft text-primary">
          <Icon className="size-5" aria-hidden="true" />
          <span className="sr-only">{KIND_LABEL[run.kind]}</span>
        </span>
        <span className="min-w-0 flex-1 basis-48">
          <span className="block truncate text-[15px] font-medium text-text">{run.title}</span>
          <span className="block text-[13px] text-muted">
            {relativeTime(run.at)} · {formatDuration(run.durationMs)}
          </span>
        </span>
        <StatusChip status={run.status} />
        <ChevronDown aria-hidden="true" className={cn("size-4 text-muted transition-transform duration-150", open && "rotate-180")} />
      </button>
      <div id={panelId} hidden={!open} className="border-t border-border bg-surface-muted px-4 py-3 text-[13px] text-text">
        <p>{run.detail}</p>
        <p className="mt-1 text-muted">Retries: {run.retries}</p>
      </div>
    </li>
  );
}
