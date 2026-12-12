"use client";

import { useEffect, useState } from "react";
import Link from "next/link";
import { Gauge } from "lucide-react";
import { Tooltip, TooltipContent, TooltipTrigger } from "@/components/ui/tooltip";
import { getUsageToday } from "@/lib/data/usage";
import { formatUsd } from "@/lib/money";
import { cn } from "@/lib/utils";

/** Today's spend and cap, refreshed every 60 seconds; null until the first answer. */
function useToday(): { spent: number; cap: number } | null {
  const [today, setToday] = useState<{ spent: number; cap: number } | null>(null);
  useEffect(() => {
    let live = true;
    const tick = () =>
      getUsageToday().then(
        (t) => live && setToday({ spent: Number(t.spent_usd), cap: Number(t.cap_usd) }),
        () => {},
      );
    void tick();
    const t = window.setInterval(tick, 60_000);
    return () => {
      live = false;
      window.clearInterval(t);
    };
  }, []);
  return today;
}

/** The share of the cap spent, 0–100. */
export function spendPercent(spent: number, cap: number): number {
  if (!(cap > 0)) return spent > 0 ? 100 : 0;
  return Math.min(100, Math.max(0, (spent / cap) * 100));
}

/** The sidebar footer's meter: today's model spend against the daily cap, a link to Usage. */
export function SpendMeter({
  collapsed = false,
  active = false,
  onNavigate,
}: {
  collapsed?: boolean;
  active?: boolean;
  onNavigate?: () => void;
}) {
  const today = useToday();
  const spent = today ? formatUsd(today.spent) : "—";
  const cap = today ? formatUsd(today.cap) : "—";
  const pct = today ? spendPercent(today.spent, today.cap) : 0;
  const label = `Today's model spend ${spent} / ${cap}`;
  const bar = (
    <span aria-hidden="true" className="block h-[5px] overflow-hidden rounded-full bg-surface-muted">
      <span
        className={cn("block h-full rounded-full", pct > 80 ? "bg-warning" : "bg-success")}
        style={{ width: `${pct}%` }}
      />
    </span>
  );
  if (collapsed) {
    return (
      <Tooltip>
        <TooltipTrigger asChild>
          <Link
            href="/usage"
            onClick={onNavigate}
            aria-label={label}
            aria-current={active ? "page" : undefined}
            className="flex flex-col items-center gap-1.5 rounded-[12px] px-2 py-2 text-muted shadow-[inset_0_0_0_1px_var(--border)] outline-none hover:text-text focus-visible:ring-2 focus-visible:ring-primary aria-[current=page]:bg-surface"
          >
            <Gauge className="size-4" aria-hidden="true" />
            <span className="w-full">{bar}</span>
          </Link>
        </TooltipTrigger>
        <TooltipContent side="right">{label}</TooltipContent>
      </Tooltip>
    );
  }
  return (
    <Link
      href="/usage"
      onClick={onNavigate}
      aria-label={label}
      aria-current={active ? "page" : undefined}
      className="grid gap-2 rounded-[14px] p-3 shadow-[inset_0_0_0_1px_var(--border)] outline-none transition-shadow hover:shadow-[inset_0_0_0_1px_var(--ink-3)] focus-visible:ring-2 focus-visible:ring-primary aria-[current=page]:bg-surface"
    >
      <span className="flex items-baseline justify-between gap-2 text-[12.5px] text-ink-3">
        <span>Today&apos;s model spend</span>
        <b className="font-mono text-[13px] font-semibold text-text">
          {spent} <span className="font-medium text-ink-3">/ {cap}</span>
        </b>
      </span>
      {bar}
    </Link>
  );
}
