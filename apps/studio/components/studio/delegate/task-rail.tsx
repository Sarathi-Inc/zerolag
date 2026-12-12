import Link from "next/link";
import { ArrowRight } from "lucide-react";
import { formatUsd } from "@/lib/money";
import { clock, type TaskStatus } from "@/lib/delegate";
import { cn } from "@/lib/utils";
import { ForgetTaught } from "./forget-taught";

const CHIP: Record<TaskStatus, { label: string; className: string }> = {
  idle: { label: "Ready", className: "bg-surface-muted text-muted" },
  working: { label: "Working", className: "bg-primary-soft text-primary-ink" },
  waiting: { label: "Waiting for you", className: "bg-warning/15 text-text" },
  asking: { label: "Needs your answer", className: "bg-warning/15 text-text" },
  done: { label: "Done", className: "bg-success/15 text-text" },
  stopped: { label: "Stopped", className: "bg-surface-muted text-muted" },
  error: { label: "Stopped", className: "bg-danger/10 text-danger" },
};

const card = "rounded-card border border-border bg-surface p-5";
const h2 = "text-[15px] font-bold tracking-[-0.01em] text-text";

/** Beside the task: live time and spend, what it used, and where what it learns is kept. */
export function TaskRail({
  status,
  seconds,
  spent,
  used,
  isPrivate,
  threadId,
}: {
  status: TaskStatus;
  seconds: number;
  spent: number;
  used: string[];
  isPrivate: boolean;
  /** the task's thread, for "Forget what this task taught" */
  threadId?: string;
}) {
  const chip = CHIP[status];
  return (
    <aside
      aria-label="About this task"
      className="grid grid-cols-1 gap-3.5 md:grid-cols-3 min-[1120px]:sticky min-[1120px]:top-6 min-[1120px]:flex min-[1120px]:flex-col"
    >
      <section className={card}>
        <div className="mb-3.5 flex items-center justify-between gap-2.5">
          <h2 className={h2}>Live</h2>
          <span role="status" className={cn("inline-flex h-6 items-center rounded-full px-2.5 text-xs font-semibold", chip.className)}>
            {chip.label}
          </span>
        </div>
        <dl className="grid grid-cols-2 gap-x-3 gap-y-3.5">
          <div>
            <dt className="text-[12px] text-ink-3">Elapsed</dt>
            <dd className="mt-0.5 font-mono text-[20px] font-semibold tracking-[-0.02em] text-text">{clock(seconds)}</dd>
          </div>
          <div>
            <dt className="text-[12px] text-ink-3">Model spend</dt>
            <dd className="mt-0.5 font-mono text-[20px] font-semibold tracking-[-0.02em] text-text">{formatUsd(spent)}</dd>
          </div>
        </dl>
        <p className="mt-3 text-[12.5px] leading-normal text-ink-3">Counts toward today&apos;s cap.</p>
      </section>
      <section className={card}>
        <h2 className={h2}>What it used</h2>
        {used.length ? (
          <ul className="mt-2">
            {used.map((u) => (
              <li key={u} className="border-t border-border py-2 text-[13.5px] font-semibold text-text first:border-t-0">
                {u}
              </li>
            ))}
          </ul>
        ) : (
          <p className="mt-2 text-[13.5px] text-muted">Nothing yet.</p>
        )}
        <p className="mt-3 text-[12.5px] leading-normal text-ink-3">
          Apps it can use are in{" "}
          <Link href="/connections" className="font-semibold text-muted underline-offset-[3px] hover:underline">
            Connections
          </Link>
          .
        </p>
      </section>
      {!isPrivate ? (
        <section className={card}>
          <h2 className={h2}>Memory</h2>
          <p className="mt-2 text-[13.5px] leading-normal text-muted">
            What it learns about how you like things is kept, so the next task starts with it.
          </p>
          <p className="mt-3.5">
            <Link
              href="/memory"
              className="inline-flex items-center gap-1 text-[13.5px] font-semibold text-primary-ink underline-offset-[3px] hover:underline"
            >
              Open Memory <ArrowRight className="size-3.5" aria-hidden="true" />
            </Link>
          </p>
          {threadId ? <ForgetTaught threadId={threadId} /> : null}
        </section>
      ) : (
        <section className={card}>
          <h2 className={h2}>Private</h2>
          <p className="mt-2 text-[13.5px] leading-normal text-muted">Nothing from this task is remembered.</p>
        </section>
      )}
    </aside>
  );
}
