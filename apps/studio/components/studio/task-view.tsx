"use client";

import { useId } from "react";
import { CheckCircle2, Circle, CircleDot } from "lucide-react";
import type { TaskStatus } from "@/lib/data";
import type { PlanItem } from "@/lib/task-test";
import { cn } from "@/lib/utils";
import { Citation } from "./citation";
import { RichText } from "./rich-text";
import type { Status } from "./status-chip";

// Pieces of a long-running task shown both in the Test tab and in Activity.

export const STATUS_CHIP: Record<TaskStatus, { chip: Status; label: string }> = {
  queued: { chip: "waiting", label: "Queued" },
  running: { chip: "in_progress", label: "Running" },
  succeeded: { chip: "completed", label: "Finished" },
  failed: { chip: "failed", label: "Failed" },
  cancelled: { chip: "paused", label: "Cancelled" },
  stopped: { chip: "needs_attention", label: "Stopped at a limit" },
  interrupted: { chip: "failed", label: "Interrupted" },
};

export function PlanList({ items }: { items: PlanItem[] }) {
  return (
    <ul aria-label="Plan" className="mt-1.5 flex flex-col gap-1.5">
      {items.map((item, i) => (
        <li key={i} className="flex items-start gap-2 text-[13px] text-text">
          {item.status === "done" ? (
            <CheckCircle2 className="mt-0.5 size-4 shrink-0 text-success" aria-hidden="true" />
          ) : item.status === "doing" ? (
            <CircleDot className="mt-0.5 size-4 shrink-0 text-primary" aria-hidden="true" />
          ) : (
            <Circle className="mt-0.5 size-4 shrink-0 text-muted" aria-hidden="true" />
          )}
          <span className={cn(item.status === "done" && "text-muted")}>{item.text}</span>
          <span className="sr-only">
            {item.status === "done" ? "(done)" : item.status === "doing" ? "(in progress)" : "(to do)"}
          </span>
        </li>
      ))}
    </ul>
  );
}

/** A source as a chip; a link only for http(s) (anything else stays plain text). */
export function SourceLink({ url }: { url: string }) {
  if (!/^https?:\/\//i.test(url)) return <Citation source={url} />;
  return (
    <a
      href={url}
      target="_blank"
      rel="noopener noreferrer"
      className="inline-flex max-w-full rounded-full focus-visible:ring-2 focus-visible:ring-primary focus-visible:outline-none"
    >
      <Citation source={url} />
    </a>
  );
}

/** A task's result: text with safe links, else JSON. */
export function Report({ result }: { result: unknown }) {
  const headingId = useId();
  if (result === undefined || result === null || result === "") return null;
  return (
    <section aria-labelledby={headingId} className="rounded-card border border-border bg-surface p-5">
      <h3 id={headingId} className="text-[15px] font-semibold text-text">
        Report
      </h3>
      <div className="mt-3 text-[15px] leading-6 text-text">
        {typeof result === "string" ? (
          <RichText text={result} links />
        ) : (
          <pre
            tabIndex={0}
            aria-label="JSON result"
            className="max-h-[420px] overflow-auto rounded-input bg-surface-muted p-4 font-mono text-[13px] leading-relaxed break-words whitespace-pre-wrap"
          >
            <code>{JSON.stringify(result, null, 2)}</code>
          </pre>
        )}
      </div>
    </section>
  );
}
