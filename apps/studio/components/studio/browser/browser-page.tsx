"use client";

import { useEffect, useState } from "react";
import { Globe } from "lucide-react";
import { errorMessage } from "@/lib/api";
import { EMPTY_RUNS, POLL_EVERY_MS, duration, listRuns, stepsText, type BrowserRun } from "@/lib/browser";
import { EmptyState } from "@/components/studio/empty-state";
import { Skeleton } from "@/components/ui/skeleton";
import { Logins } from "@/components/studio/connections/logins";
import { RunChip } from "./run-chip";
import { RunDetail } from "./run-detail";

function Runs({ onOpen }: { onOpen: (id: string) => void }) {
  const [runs, setRuns] = useState<BrowserRun[] | null>(null);
  const [error, setError] = useState<string | null>(null);

  useEffect(() => {
    let live = true;
    const tick = () =>
      listRuns().then(
        (r) => {
          if (!live) return;
          setRuns(r);
          setError(null);
        },
        (e) => {
          if (!live) return;
          setRuns((prev) => prev ?? []);
          setError(errorMessage(e));
        },
      );
    void tick();
    const t = window.setInterval(tick, POLL_EVERY_MS * 2);
    return () => {
      live = false;
      window.clearInterval(t);
    };
  }, []);

  if (!runs) return <Skeleton className="h-24 w-full" />;
  return (
    <section aria-label="Browser jobs" className="flex flex-col gap-3">
      <h2 className="text-xl font-semibold text-text">Jobs</h2>
      {error ? (
        <p role="alert" className="text-[13px] text-danger">
          {error}
        </p>
      ) : null}
      {runs.length === 0 && !error ? (
        <EmptyState icon={Globe} title={EMPTY_RUNS} body="When an agent works in a browser, its jobs show up here." />
      ) : (
        <ul className="flex flex-col gap-2">
          {runs.map((r) => (
            <li key={r.id}>
              <button
                type="button"
                onClick={() => onOpen(r.id)}
                className="flex w-full items-center justify-between gap-3 rounded-card border border-border bg-surface px-4 py-3 text-left outline-none hover:bg-surface-muted focus-visible:ring-2 focus-visible:ring-primary"
              >
                <span className="min-w-0">
                  <span className="block truncate text-[15px] font-medium text-text">{r.goal}</span>
                  <span className="block text-[13px] text-muted">
                    {r.agent} · {stepsText(r.steps)} · {duration(r)}
                  </span>
                </span>
                <RunChip status={r.status} />
              </button>
            </li>
          ))}
        </ul>
      )}
    </section>
  );
}

export function BrowserPage() {
  const [open, setOpen] = useState<string | null>(null);
  if (open) return <RunDetail id={open} onBack={() => setOpen(null)} />;
  return (
    <div className="flex flex-col gap-8">
      <Runs onOpen={setOpen} />
      <Logins />
    </div>
  );
}
