"use client";

import { useEffect, useState } from "react";
import { getUsage, getUsageBreakdown, type UsageBreakdown, type UsageSummary } from "@/lib/data";
import { PageHeader } from "@/components/studio/page-header";
import { UsageChart } from "@/components/studio/usage-chart";
import { Skeleton } from "@/components/ui/skeleton";

const usd = (n: number | string) => `$${Number(n).toFixed(2)}`;

function Breakdown({ title, rows }: { title: string; rows: { label: string; spent_usd: number }[] }) {
  const max = Math.max(0.01, ...rows.map((r) => r.spent_usd));
  return (
    <section className="rounded-card border border-border bg-surface p-5">
      <h2 className="text-xl font-semibold text-text">{title}</h2>
      <div role="table" aria-label={title} className="mt-3">
        <div role="row" className="sr-only">
          <span role="columnheader">Name</span>
          <span role="columnheader">Spend</span>
        </div>
        {rows.map((r) => (
          <div key={r.label} role="row" className="border-t border-border py-3 first:border-t-0">
            <div className="flex flex-col gap-1 sm:flex-row sm:items-center sm:justify-between sm:gap-4">
              <span role="cell" className="min-w-0 truncate text-[15px] text-text">
                {r.label}
              </span>
              <span role="cell" className="text-[15px] font-medium text-text tabular-nums">
                {usd(r.spent_usd)}
              </span>
            </div>
            <div aria-hidden="true" className="mt-2 h-1.5 rounded-full bg-surface-muted">
              <div className="h-full rounded-full" style={{ width: `${(r.spent_usd / max) * 100}%`, background: "color-mix(in srgb, var(--muted) 65%, var(--surface))" }} />
            </div>
          </div>
        ))}
      </div>
    </section>
  );
}

export default function Page() {
  const [usage, setUsage] = useState<UsageSummary | null>(null);
  const [data, setData] = useState<UsageBreakdown | null>(null);

  useEffect(() => {
    let live = true;
    getUsage().then((u) => live && setUsage(u));
    getUsageBreakdown().then((d) => live && setData(d));
    return () => {
      live = false;
    };
  }, []);

  const spent = usage ? Number(usage.spent_usd) : 0;
  const cap = usage ? Number(usage.cap_usd) : 1;
  const pct = Math.min(100, (spent / cap) * 100);

  return (
    <div className="mx-auto w-full max-w-[1100px] pt-6 md:pt-8">
      <PageHeader title="Usage" description="Model spend across your workspace." />
      <div className="mt-6 flex flex-col gap-6">
        <section className="rounded-card border border-border bg-surface p-5" aria-labelledby="today-h">
          <h2 id="today-h" className="text-[13px] text-muted">
            Today
          </h2>
          {usage ? (
            <>
              <p className="mt-1 text-[28px] leading-tight font-semibold text-text">
                {usd(usage.spent_usd)} of {usd(usage.cap_usd)}
              </p>
              <div
                role="progressbar"
                aria-label="Spent today"
                aria-valuemin={0}
                aria-valuemax={cap}
                aria-valuenow={spent}
                aria-valuetext={`${usd(spent)} of ${usd(cap)}`}
                className="mt-3 h-2 rounded-full bg-surface-muted"
              >
                <div className="h-full rounded-full bg-primary-solid" style={{ width: `${pct}%` }} />
              </div>
              <p className="mt-2 text-xs text-muted">
                {usd(usage.remaining_usd)} left. Resets at 00:00 UTC.
              </p>
            </>
          ) : (
            <Skeleton className="mt-2 h-20 rounded-input" />
          )}
        </section>

        <section className="rounded-card border border-border bg-surface p-5" aria-labelledby="week-h">
          <h2 id="week-h" className="text-xl font-semibold text-text">
            Last 7 days
          </h2>
          <div className="mt-3">{data ? <UsageChart daily={data.daily} /> : <Skeleton className="h-56 rounded-input" />}</div>
        </section>

        {data ? (
          <div className="grid gap-6 lg:grid-cols-2">
            <Breakdown title="By model" rows={data.byModel} />
            <Breakdown title="By agent" rows={data.byAgent} />
          </div>
        ) : (
          <Skeleton className="h-48 rounded-card" />
        )}
      </div>
    </div>
  );
}
