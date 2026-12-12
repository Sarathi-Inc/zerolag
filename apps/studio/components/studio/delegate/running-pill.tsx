import Link from "next/link";
import { threadHref } from "@/lib/assistant";
import { cn } from "@/lib/utils";

export type PillState = "working" | "waiting" | "asking" | "done";
export interface Pill {
  id: string;
  title: string;
  state: PillState;
}

export const PILL_LABEL: Record<PillState, string> = {
  working: "Still working on",
  waiting: "Waiting for your OK on",
  asking: "Has a question:",
  done: "Finished:",
};

const DOT: Record<PillState, string> = {
  working: "bg-primary motion-safe:animate-pulse",
  waiting: "bg-warning",
  asking: "bg-warning",
  done: "bg-success",
};

/** The task that is running, waiting, asking, or finished and not yet opened: one link back to it. */
export function RunningPill({ pill }: { pill: Pill }) {
  return (
    <Link
      href={threadHref(pill.id)}
      className="inline-flex h-[34px] max-w-full items-center gap-2.5 rounded-button border border-border bg-surface pr-3.5 pl-3 text-[13px] text-muted shadow-[0_1px_2px_rgb(0_0_0/0.04)] hover:border-ink-3 focus-visible:ring-2 focus-visible:ring-primary focus-visible:outline-none"
    >
      <span aria-hidden="true" className={cn("size-2 shrink-0 rounded-full", DOT[pill.state])} />
      <span className="whitespace-nowrap">{PILL_LABEL[pill.state]}</span>
      <b className="min-w-0 truncate font-semibold text-text">{pill.title}</b>
    </Link>
  );
}
