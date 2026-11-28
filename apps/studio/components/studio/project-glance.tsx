"use client";

import { useEffect, useState, type ReactNode } from "react";
import Link from "next/link";
import {
  getProjectUsage,
  listProjectRuns,
  listProjectVersions,
  type PlanVersion,
  type RunsPage,
  type UsageReport,
} from "@/lib/data";
import { formatUsd } from "@/lib/money";
import { RunLine, SOURCE_LABEL } from "./project-activity";
import { changedText, currentVersion } from "./project-versions";
import { relativeTime } from "./agent-row";
import { Skeleton } from "@/components/ui/skeleton";

const linkClass =
  "text-[13px] font-medium text-primary-ink hover:underline focus-visible:ring-2 focus-visible:ring-primary focus-visible:outline-none";

function Section({ id, title, action, children }: { id: string; title: string; action?: ReactNode; children: ReactNode }) {
  return (
    <section aria-labelledby={id} className="min-w-0">
      <div className="flex items-center justify-between gap-3">
        <h2 id={id} className="text-xl font-semibold text-text">
          {title}
        </h2>
        {action}
      </div>
      <div className="mt-4">{children}</div>
    </section>
  );
}

/** Each read settles on its own; a failed one shows a quiet line, never blocks the overview. */
function useLoad<T>(load: () => Promise<T>, key: string): T | null | "failed" {
  const [state, setState] = useState<{ key: string; value: T | "failed" } | null>(null);
  useEffect(() => {
    let live = true;
    load().then(
      (value) => live && setState({ key, value }),
      () => live && setState({ key, value: "failed" }),
    );
    return () => {
      live = false;
    };
    // `key` names the request; `load` is recreated each render
    // eslint-disable-next-line react-hooks/exhaustive-deps
  }, [key]);
  return state?.key === key ? state.value : null;
}

const quiet = "rounded-card border border-border bg-surface p-5 text-[15px] text-muted";

/** The overview's lower row for a real agent: its latest runs, its current version and its spend. */
export function ProjectGlance({ projectId }: { projectId: string }) {
  const runs = useLoad<RunsPage>(() => listProjectRuns(projectId, { limit: 5 }), `runs:${projectId}`);
  const versions = useLoad<PlanVersion[]>(() => listProjectVersions(projectId), `versions:${projectId}`);
  const usage = useLoad<UsageReport>(() => getProjectUsage(projectId, 30), `usage:${projectId}`);
  const base = `/agents/${projectId}`;

  const current = versions && versions !== "failed" ? versions.find((v) => v.version === currentVersion(versions)) : null;

  return (
    <div className="grid grid-cols-1 gap-10 xl:grid-cols-[minmax(0,2fr)_minmax(0,1fr)]">
      <Section
        id="recent-runs-h"
        title="Recent runs"
        action={
          <Link href={`${base}/activity`} className={linkClass}>
            View all
          </Link>
        }
      >
        {runs === null ? (
          <Skeleton className="h-40 rounded-card" />
        ) : runs === "failed" ? (
          <p className={quiet}>Runs couldn&apos;t load. Open Activity to try again.</p>
        ) : runs.source === null ? (
          <p className={quiet}>Deploy or start a test session to see runs.</p>
        ) : runs.runs.length === 0 ? (
          <p className={quiet}>No runs yet on the {SOURCE_LABEL[runs.source].toLowerCase()}.</p>
        ) : (
          <ul aria-label="Recent runs" className="divide-y divide-border overflow-hidden rounded-card border border-border bg-surface">
            {runs.runs.slice(0, 5).map((r) => (
              <RunLine key={r.id} run={r} />
            ))}
          </ul>
        )}
      </Section>
      <div className="flex flex-col gap-10">
        <Section
          id="version-h"
          title="Version"
          action={
            <Link href={`${base}/versions`} className={linkClass}>
              View versions
            </Link>
          }
        >
          <div className="rounded-card border border-border bg-surface p-5">
            {versions === null ? (
              <Skeleton className="h-14 rounded-input" />
            ) : current ? (
              <>
                <div className="flex items-center gap-2">
                  <span className="rounded-full bg-primary-soft px-2.5 py-0.5 text-xs font-medium text-primary-ink">v{current.version}</span>
                  <span className="text-[13px] text-muted">Current version</span>
                </div>
                <p className="mt-3 text-[15px] text-text">{changedText(current)}</p>
                <p className="mt-1 text-[13px] text-muted">Saved {relativeTime(current.createdAt)}</p>
              </>
            ) : (
              <p className="text-[15px] text-muted">{versions === "failed" ? "Versions couldn't load." : "No versions yet."}</p>
            )}
          </div>
        </Section>
        <Section id="spend-h" title="Spend">
          <div className="rounded-card border border-border bg-surface p-5">
            {usage === null ? (
              <Skeleton className="h-14 rounded-input" />
            ) : usage === "failed" ? (
              <p className="text-[15px] text-muted">Spend couldn&apos;t load.</p>
            ) : (
              <>
                <p className="text-[28px] leading-tight font-semibold text-text tabular-nums">{formatUsd(usage.totals.costUsd)}</p>
                <p className="mt-1 text-[13px] text-muted">
                  {usage.totals.calls.toLocaleString("en-US")} model call{usage.totals.calls === 1 ? "" : "s"} in the last 30 days ·{" "}
                  {formatUsd(usage.today.spentUsd)} today
                </p>
                <Link href="/usage" className={`${linkClass} mt-3 inline-block`}>
                  See all usage
                </Link>
              </>
            )}
          </div>
        </Section>
      </div>
    </div>
  );
}
