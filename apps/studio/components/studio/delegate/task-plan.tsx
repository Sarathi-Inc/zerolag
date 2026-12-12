import { Check } from "lucide-react";
import type { PlanState, StepSummary } from "@/lib/delegate";
import { cn } from "@/lib/utils";

/** The plan it shared before starting, ticking as it goes. A finished step lists the tool
 *  steps it ran, in words. */
export function TaskPlan({
  steps,
  groups,
  active,
}: {
  steps: { text: string; state: PlanState }[];
  groups: StepSummary[][];
  /** the job is running or waiting: the current step spins */
  active: boolean;
}) {
  return (
    <section aria-labelledby="dg-plan-h" className="overflow-hidden rounded-card border border-border bg-surface">
      <div className="flex flex-wrap items-baseline justify-between gap-3 border-b border-border px-5 py-4">
        <h2 id="dg-plan-h" className="text-[15px] font-bold tracking-[-0.01em] text-text">
          Plan
        </h2>
        <span className="text-[13px] text-ink-3">
          Shared before it started · {steps.length} {steps.length === 1 ? "step" : "steps"}
        </span>
      </div>
      <ol>
        {steps.map((s, i) => {
          const tools = s.state === "done" ? (groups[i] ?? []) : [];
          return (
            <li
              key={i}
              data-state={s.state}
              aria-current={s.state === "now" && active ? "step" : undefined}
              className={cn(
                "grid grid-cols-[26px_minmax(0,1fr)] items-start gap-3.5 border-t border-border px-5 py-3.5 first:border-t-0",
                s.state === "now" && active && "bg-primary-soft/45",
              )}
            >
              <span
                className={cn(
                  "relative grid size-6 place-items-center rounded-full font-mono text-[11px] font-semibold",
                  s.state === "done" && "bg-success/15 text-success",
                  s.state === "now" && "text-primary-ink ring-2 ring-primary-soft ring-inset",
                  s.state === "todo" && "text-ink-3 ring-[1.5px] ring-border ring-inset",
                )}
              >
                {s.state === "done" ? (
                  <>
                    <Check className="size-[13px] stroke-[2.2]" aria-hidden="true" />
                    <span className="sr-only">Done:</span>
                  </>
                ) : (
                  i + 1
                )}
                {s.state === "now" && active ? (
                  <span
                    aria-hidden="true"
                    className="absolute inset-0 rounded-full border-2 border-transparent border-t-primary motion-safe:animate-spin"
                  />
                ) : null}
              </span>
              <span className="min-w-0">
                <b
                  className={cn(
                    "block text-[15px] tracking-[-0.01em] break-words",
                    s.state === "todo" ? "font-medium text-ink-3" : "font-semibold text-text",
                  )}
                >
                  {s.text}
                </b>
                {tools.length ? (
                  <ul className="mt-1 flex flex-col gap-0.5">
                    {tools.map((t) => (
                      <li key={t.seq} className="font-mono text-[12px] leading-normal break-words text-ink-3">
                        {t.summary}
                      </li>
                    ))}
                  </ul>
                ) : null}
              </span>
            </li>
          );
        })}
      </ol>
    </section>
  );
}
