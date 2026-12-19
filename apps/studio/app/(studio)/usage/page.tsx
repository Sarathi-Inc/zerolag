"use client";

import { useEffect, useState, type ReactNode } from "react";
import Link from "next/link";
import { BarChart3, CloudOff } from "lucide-react";
import { agentShareLine, getUsageReport, getUsageToday, type UsageReport, type UsageSource, type UsageToday } from "@/lib/data";
import { compactTokens, formatUsd } from "@/lib/money";
import { PageHeader } from "@/components/studio/page-header";
import { UsageChart } from "@/components/studio/usage-chart";
import { EmptyState } from "@/components/studio/empty-state";
import { Button, buttonVariants } from "@/components/ui/button";
import { Skeleton } from "@/components/ui/skeleton";

const DAYS = 30;

const SOURCES: { source: UsageSource; label: string; hint: string }[] = [
  { source: "builder", label: "Building agents", hint: "Planning, building and improving with Zerolag" },
  { source: "test", label: "Test sessions", hint: "Your agents in Try, their build checks and saved tests" },
  { source: "deployed", label: "Deployed agents", hint: "Calls to your live agents" },
  { source: "api", label: "Your API tokens", hint: "Your own code, through the gateway" },
  { source: "tools", label: "Tools", hint: "Web search, page reads and other built-in tools" },
  { source: "knowledge", label: "Knowledge (adding documents)", hint: "Reading and indexing the documents you upload" },
  { source: "assistant", label: "Delegate", hint: "Tasks you handed to Delegate" },
  { source: "employees", label: "AI employees", hint: "Routine runs and chats with your AI employees" },
  { source: "other", label: "Other", hint: "Memory upkeep and other background work" },
];

const calls = (n: number) => `${n.toLocaleString("en-US")} call${n === 1 ? "" : "s"}`;

/** "in 5 h 12 min" until the cap resets. */
/** The reset as a clock time in the browser's zone, e.g. "00:00" or "5:30 AM". */
function resetTime(iso: string): string {
  return new Date(iso).toLocaleTimeString([], { hour: "numeric", minute: "2-digit" });
}

function untilReset(iso: string, now = Date.now()): string {
  const mins = Math.max(0, Math.round((new Date(iso).getTime() - now) / 60000));
  const h = Math.floor(mins / 60);
  const m = mins % 60;
  return h ? `in ${h} h ${m} min` : `in ${m} min`;
}

interface Row {
  key: string;
  label: ReactNode;
  detail?: string;
  costUsd: number;
  calls: number;
}

/** A ranked list: label and spend on one line, calls (and more) below, a bar for share. */
function Breakdown({ title, rows, note }: { title: string; rows: Row[]; note?: string }) {
  const max = Math.max(0, ...rows.map((r) => r.costUsd));
  const hid = `${title.toLowerCase().split(/[^a-z0-9]+/).filter(Boolean).join("-")}-h`;
  return (
    <section aria-labelledby={hid} className="rounded-card border border-border bg-surface p-5">
      <h2 id={hid} className="text-xl font-semibold text-text">
        {title}
      </h2>
      {note ? <p className="mt-1 text-[13px] text-muted">{note}</p> : null}
      <div role="table" aria-label={title} className="mt-3">
        <div role="row" className="sr-only">
          <span role="columnheader">Name</span>
          <span role="columnheader">Spend</span>
        </div>
        {rows.length === 0 ? (
          <p className="py-3 text-[15px] text-muted">Nothing in the last {DAYS} days.</p>
        ) : (
          rows.map((r) => (
            <div key={r.key} role="row" className="border-t border-border py-3 first:border-t-0">
              <div className="flex items-start justify-between gap-4">
                <span role="cell" className="min-w-0">
                  <span className="block truncate text-[15px] text-text">{r.label}</span>
                  <span className="block text-[13px] text-muted">
                    {calls(r.calls)}
                    {r.detail ? ` · ${r.detail}` : ""}
                  </span>
                </span>
                <span role="cell" className="shrink-0 text-[15px] font-medium text-text tabular-nums">
                  {formatUsd(r.costUsd)}
                </span>
              </div>
              <div aria-hidden="true" className="mt-2 h-1.5 rounded-full bg-surface-muted">
                <div
                  className="h-full rounded-full"
                  style={{
                    width: `${max > 0 ? (r.costUsd / max) * 100 : 0}%`,
                    background: "color-mix(in srgb, var(--muted) 65%, var(--surface))",
                  }}
                />
              </div>
            </div>
          ))
        )}
      </div>
    </section>
  );
}

const linkClass =
  "rounded-sm text-primary-ink hover:underline focus-visible:ring-2 focus-visible:ring-primary focus-visible:outline-none";

function Today({ report, extra }: { report: UsageReport | null; extra: UsageToday | null }) {
  const spent = report?.today.spentUsd ?? 0;
  const cap = report?.today.capUsd ?? 0;
  const pct = cap > 0 ? Math.min(100, (spent / cap) * 100) : 0;
  const left = Math.max(0, cap - spent);
  return (
    <section className="rounded-card border border-border bg-surface p-5" aria-labelledby="today-h">
      <h2 id="today-h" className="text-[13px] text-muted">
        Today
      </h2>
      {report ? (
        <>
          <p className="mt-1 text-[28px] leading-tight font-semibold text-text tabular-nums">
            {formatUsd(spent)} <span className="text-muted">of {formatUsd(cap)}</span>
          </p>
          <div
            role="progressbar"
            aria-label="Spent today"
            aria-valuemin={0}
            aria-valuemax={cap}
            aria-valuenow={spent}
            aria-valuetext={`${formatUsd(spent)} of ${formatUsd(cap)}`}
            className="mt-3 h-2 rounded-full bg-surface-muted"
          >
            <div
              className={pct >= 100 ? "h-full rounded-full bg-danger" : "h-full rounded-full bg-primary-solid"}
              style={{ width: `${pct}%` }}
            />
          </div>
          <p className="mt-2 text-xs text-muted">
            {pct >= 100 ? "Daily cap reached — model calls pause until it resets. " : `${formatUsd(left)} left today. `}
            Resets at {resetTime(report.today.resetsAt)} ({untilReset(report.today.resetsAt)}).
          </p>
          <p className="text-xs text-muted">{agentShareLine(report.today)}</p>
          {extra?.monthly_cap_usd != null && extra.month_spent_usd !== undefined ? (
            <p className="mt-1 text-xs text-muted">
              This month: {formatUsd(Number(extra.month_spent_usd))} of {formatUsd(Number(extra.monthly_cap_usd))}.
            </p>
          ) : null}
        </>
      ) : (
        <Skeleton className="mt-2 h-20 rounded-input" />
      )}
    </section>
  );
}

export default function Page() {
  const [report, setReport] = useState<UsageReport | null>(null);
  const [failed, setFailed] = useState(false);
  const [extra, setExtra] = useState<UsageToday | null>(null);
  const [attempt, setAttempt] = useState(0);

  useEffect(() => {
    let live = true;
    getUsageReport(DAYS).then(
      (r) => live && setReport(r),
      () => live && setFailed(true),
    );
    // the limit sentence and monthly figures are extras: the page works without them
    getUsageToday().then(
      (t) => live && setExtra(t),
      () => {},
    );
    return () => {
      live = false;
    };
  }, [attempt]);

  const empty = report && report.totals.calls === 0;

  return (
    <div className="mx-auto w-full max-w-[1100px] pt-6 md:pt-8">
      <PageHeader title="Usage" description="Model spend and calls across your agents. Days follow your time zone." />
      {failed ? (
        <div className="mt-6">
          <EmptyState
            icon={CloudOff}
            title="Can't load your usage"
            body="Check your connection and try again."
            action={
              <Button
                onClick={() => {
                  setFailed(false);
                  setAttempt((n) => n + 1);
                }}
              >
                Retry
              </Button>
            }
          />
        </div>
      ) : (
        <div className="mt-6 flex flex-col gap-6">
          {extra?.limit_message ? (
            <p role="alert" className="rounded-card border border-border bg-surface-muted p-4 text-[15px] text-text">
              {extra.limit_message}
            </p>
          ) : null}
          <Today report={report} extra={extra} />

          {empty ? (
            <EmptyState
              icon={BarChart3}
              title="No model calls yet"
              body="Spend shows up here as you build and test agents, as your deployed agents answer, and as your own code calls the gateway."
              action={
                <Link href="/home" className={buttonVariants()}>
                  Build an agent
                </Link>
              }
            />
          ) : (
            <>
              <section className="rounded-card border border-border bg-surface p-5" aria-labelledby="days-h">
                <div className="flex flex-wrap items-baseline justify-between gap-x-4 gap-y-1">
                  <h2 id="days-h" className="text-xl font-semibold text-text">
                    Last {DAYS} days
                  </h2>
                  {report ? (
                    <p className="text-[13px] text-muted tabular-nums">
                      {formatUsd(report.totals.costUsd)} · {calls(report.totals.calls)}
                    </p>
                  ) : null}
                </div>
                <div className="mt-3">
                  {report ? <UsageChart daily={report.daily} /> : <Skeleton className="h-56 rounded-input" />}
                </div>
              </section>

              {report ? (
                <div className="grid gap-6 lg:grid-cols-2">
                  <Breakdown
                    title="By source"
                    rows={SOURCES.map((s) => {
                      const r = report.bySource.find((x) => x.source === s.source);
                      return { key: s.source, label: s.label, detail: s.hint, costUsd: r?.costUsd ?? 0, calls: r?.calls ?? 0 };
                    })}
                  />
                  <Breakdown
                    title="By model"
                    rows={report.byModel.map((m) => ({
                      key: m.modelId,
                      label: m.label,
                      detail: `${compactTokens(m.inputTokens)} in / ${compactTokens(m.outputTokens)} out`,
                      costUsd: m.costUsd,
                      calls: m.calls,
                    }))}
                  />
                  <div className="lg:col-span-2">
                    <Breakdown
                      title="By agent"
                      rows={report.byAgent.map((a) => ({
                        key: a.projectId ?? a.name,
                        label: a.projectId ? (
                          <Link href={`/agents/${a.projectId}`} className={linkClass}>
                            {a.name}
                          </Link>
                        ) : (
                          a.name
                        ),
                        costUsd: a.costUsd,
                        calls: a.calls,
                      }))}
                    />
                  </div>
                </div>
              ) : (
                <Skeleton className="h-48 rounded-card" />
              )}
            </>
          )}
        </div>
      )}
    </div>
  );
}
