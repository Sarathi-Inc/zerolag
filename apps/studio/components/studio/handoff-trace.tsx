"use client";

import { useEffect, useId, useState } from "react";
import Link from "next/link";
import { ArrowRight } from "lucide-react";
import { errorMessage } from "@/lib/api";
import { POLL_EVERY_MS } from "@/lib/assistant";
import {
  getTrace,
  traceTotal,
  traceTree,
  type HandoffTrace as Trace,
  type TraceNode,
} from "@/lib/data";
import { finishedIn } from "@/lib/delegate";
import { formatUsd } from "@/lib/money";
import { cn } from "@/lib/utils";
import { buttonVariants } from "@/components/ui/button";

const STATUS: Record<string, string> = {
  queued: "Waiting",
  running: "Running",
  done: "Done",
  failed: "Failed",
  stopped: "Stopped",
};

/** One line of the trace, in tree order. Names are plain text: the trace gives names only, so a
 *  member deleted since still reads correctly. */
export interface TraceRow {
  id: string;
  /** nesting under the hand-off whose job made it (0: asked by the task's own agent) */
  level: number;
  from: string;
  to: string;
  status: string;
  cost: string;
  preview: string;
  /** its answer was sent back with a fix */
  sentBack: boolean;
  waited: boolean;
  /** how long it took; empty while it hasn't ended */
  time: string;
}

function seconds(from: string, to: string | null): number | null {
  if (!to) return null;
  const s = (Date.parse(to) - Date.parse(from)) / 1000;
  return Number.isFinite(s) ? s : null;
}

/** The trace as rows, depth first in creation order. */
export function traceRows(trace: Trace): TraceRow[] {
  const sentBack = new Set(
    trace.handoffs
      .map((h) => h.send_back_of)
      .filter((id): id is string => !!id),
  );
  const out: TraceRow[] = [];
  const walk = (nodes: TraceNode[], level: number) => {
    for (const { handoff: h, children } of nodes) {
      const took = seconds(h.created_at, h.ended_at);
      out.push({
        id: h.id,
        level,
        from: h.from,
        to: h.to,
        status: STATUS[h.status] ?? h.status,
        cost: formatUsd(Number.parseFloat(h.cost_usd) || 0),
        preview: h.request_preview,
        sentBack: sentBack.has(h.id),
        waited: h.waited_on_approval,
        time: took === null ? "" : finishedIn(took),
      });
      walk(children, level + 1);
    }
  };
  walk(traceTree(trace), 0);
  return out;
}

/** "3 hand-offs · $0.40 in all", or "… so far" while the task's job still runs. */
export function traceCountLine(trace: Trace, soFar = false): string {
  const n = trace.handoffs.length;
  return `${n} ${n === 1 ? "hand-off" : "hand-offs"} · $${traceTotal(trace)} ${soFar ? "so far" : "in all"}`;
}

const ACTIVE = new Set(["queued", "running", "waiting"]);

/** Where a thread's traces go: each job's after its last message (by message id), and the jobs
 *  with no message there (`jobIds` not seen in `messages`) at the end. Each job is its own task
 *  root; one without hand-offs renders nothing. */
export function traceSpots(
  messages: { id: string; job_id?: string | null }[],
  jobIds: (string | null | undefined)[] = [],
): { after: Map<string, string[]>; trailing: string[] } {
  const last = new Map<string, string>();
  for (const m of messages) if (m.job_id) last.set(m.job_id, m.id);
  const after = new Map<string, string[]>();
  for (const [job, id] of last) after.set(id, [...(after.get(id) ?? []), job]);
  const trailing = [...new Set(jobIds.filter((j): j is string => !!j && !last.has(j)))];
  return { after, trailing };
}

function Tag({ children }: { children: string }) {
  return (
    <span className="rounded-full border border-border bg-surface-muted px-2 py-0.5 text-[12px] font-medium text-text">
      {children}
    </span>
  );
}

/** A task's hand-offs: who asked whom, each step's status, cost and time. Nothing without any. */
export function HandoffTraceView({
  trace,
  closeHref,
  running,
  className,
}: {
  trace: Trace | null;
  /** opened from a link: Close goes here */
  closeHref?: string;
  /** the task's job still runs (the total is "so far"); unset: read from the root job */
  running?: boolean;
  className?: string;
}) {
  const headingId = useId();
  if (!trace || trace.handoffs.length === 0) return null;
  const rows = traceRows(trace);
  const soFar = running ?? ACTIVE.has(trace.root.status);
  return (
    <section
      aria-labelledby={headingId}
      className={cn("rounded-card border border-border bg-surface", className)}
    >
      <div className="flex flex-wrap items-center justify-between gap-2 border-b border-border px-5 py-3">
        <div className="min-w-0">
          <h2
            id={headingId}
            className="text-[15px] font-bold tracking-[-0.01em] text-text"
          >
            Hand-offs
          </h2>
          <p className="font-mono text-[12.5px] text-ink-3">
            {traceCountLine(trace, soFar)}
          </p>
        </div>
        {closeHref ? (
          <Link
            href={closeHref}
            className={buttonVariants({ variant: "tertiary", size: "sm" })}
          >
            Close
          </Link>
        ) : null}
      </div>
      <ol className="flex flex-col">
        {rows.map((r) => (
          <li
            key={r.id}
            className="flex flex-col gap-1 border-b border-border px-5 py-3 last:border-b-0"
            style={{
              paddingLeft: `calc(1.25rem + ${Math.min(r.level, 3) * 1.25}rem)`,
            }}
          >
            <div className="flex flex-wrap items-center gap-x-2 gap-y-1 text-[14px] text-text">
              <span className="font-medium">{r.from}</span>
              <ArrowRight className="size-3.5 text-muted" aria-label="asked" />
              <span className="font-medium">{r.to}</span>
              <span className="text-[13px] text-muted">· {r.status}</span>
              {r.sentBack ? <Tag>Sent back</Tag> : null}
              {r.waited ? <Tag>Waited for your approval</Tag> : null}
              <span className="ml-auto font-mono text-[12.5px] text-ink-3">
                {r.cost}
                {r.time ? ` · ${r.time}` : ""}
              </span>
            </div>
            {r.preview ? (
              <p className="line-clamp-2 text-[13px] break-words text-muted">
                {r.preview}
              </p>
            ) : null}
          </li>
        ))}
      </ol>
    </section>
  );
}

/** Loads a task's trace (any job of it); renders nothing until it has hand-offs to show.
 *  `running`: the job still runs, so it is read again while it does and once when it ends. */
export function HandoffTrace({
  jobId,
  closeHref,
  running,
  className,
}: {
  jobId: string;
  closeHref?: string;
  running?: boolean;
  className?: string;
}) {
  const [trace, setTrace] = useState<Trace | null>(null);
  const [error, setError] = useState<string | null>(null);
  useEffect(() => {
    let live = true;
    const load = () =>
      getTrace(jobId).then(
        (t) => {
          if (!live) return;
          setTrace(t);
          setError(null);
        },
        (e) => live && setError(errorMessage(e, "The hand-offs couldn't load.")),
      );
    load();
    const t = running ? window.setInterval(load, POLL_EVERY_MS) : undefined;
    return () => {
      live = false;
      if (t !== undefined) window.clearInterval(t);
    };
  }, [jobId, running]);
  // Opened on purpose (a link): say so when it can't load; elsewhere stay quiet.
  if (error && closeHref)
    return (
      <p role="alert" className="text-[14px] text-danger">
        {error}
      </p>
    );
  return (
    <HandoffTraceView
      trace={trace}
      closeHref={closeHref}
      running={running}
      className={className}
    />
  );
}
