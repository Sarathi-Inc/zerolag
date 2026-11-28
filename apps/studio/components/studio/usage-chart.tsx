"use client";

import { useEffect, useRef, useState } from "react";
import { formatUsd } from "@/lib/money";

const H = 220;
const PAST_FILL = "color-mix(in srgb, var(--muted) 65%, var(--surface))";
const PAD = { top: 12, right: 8, bottom: 28, left: 56 };

export interface ChartDay {
  date: string;
  costUsd: number;
  calls: number;
}

function weekday(date: string) {
  return new Date(`${date}T00:00:00Z`).toLocaleDateString("en-US", { weekday: "short", timeZone: "UTC" });
}
function monthDay(date: string) {
  return new Date(`${date}T00:00:00Z`).toLocaleDateString("en-US", { month: "short", day: "numeric", timeZone: "UTC" });
}

/** The smallest of 1, 2, 5 × 10ⁿ at or above `max`, so the axis reads in round numbers. */
export function niceTop(max: number): number {
  if (!(max > 0)) return 0.01;
  const exp = 10 ** Math.floor(Math.log10(max));
  for (const m of [1, 2, 5, 10]) if (m * exp >= max - 1e-12) return m * exp;
  return 10 * exp;
}

/**
 * Daily spend bars, oldest to today (today in the primary colour). Colours come from tokens via
 * currentColor and fill utilities. A long window labels about six days so the axis never crowds.
 */
export function UsageChart({ daily }: { daily: ChartDay[] }) {
  const ref = useRef<HTMLDivElement>(null);
  const [W, setW] = useState(0);
  useEffect(() => {
    const el = ref.current;
    if (!el) return;
    const ro = new ResizeObserver(([e]) => setW(Math.round(e.contentRect.width)));
    ro.observe(el);
    return () => ro.disconnect();
  }, []);
  const n = daily.length;
  const top = niceTop(Math.max(0, ...daily.map((d) => d.costUsd)));
  const plotW = W - PAD.left - PAD.right;
  const plotH = H - PAD.top - PAD.bottom;
  const slot = plotW / Math.max(1, n);
  const barW = Math.max(2, Math.min(36, slot * 0.6));
  const ticks = [0, top / 2, top];
  const y = (v: number) => PAD.top + plotH - (v / top) * plotH;
  const total = daily.reduce((a, d) => a + d.costUsd, 0);
  const short = n <= 7;
  // label about six evenly spaced days, always including today
  const every = short ? 1 : Math.ceil(n / (W < 480 ? 4 : 6));
  const labelled = (i: number) => short || (n - 1 - i) % every === 0;
  const label = `Daily spend over the last ${n} days, in US dollars. Total ${formatUsd(total)}.`;

  return (
    <figure className="m-0">
      <div ref={ref} className="w-full" style={{ height: H }}>
        {W > 0 ? (
          <svg width={W} height={H} viewBox={`0 0 ${W} ${H}`} role="img" aria-label={label} className="block text-primary">
            {ticks.map((t) => (
              <g key={t}>
                <line x1={PAD.left} x2={W - PAD.right} y1={y(t)} y2={y(t)} stroke="currentColor" className="text-border" strokeWidth="1" />
                <text x={PAD.left - 8} y={y(t) + 4} textAnchor="end" fontSize="12" fill="currentColor" className="text-muted">
                  {formatUsd(t)}
                </text>
              </g>
            ))}
            {daily.map((d, i) => {
              const h = (d.costUsd / top) * plotH;
              const x = PAD.left + i * slot + (slot - barW) / 2;
              return (
                <g key={d.date}>
                  <rect
                    data-bar={d.date}
                    x={x}
                    y={y(d.costUsd) - (h < 1 ? 1 - h : 0)}
                    width={barW}
                    height={Math.max(h, 1)}
                    rx={Math.min(4, barW / 2)}
                    fill={i === n - 1 ? "currentColor" : PAST_FILL}
                  >
                    <title>{`${monthDay(d.date)}: ${formatUsd(d.costUsd)} · ${d.calls} call${d.calls === 1 ? "" : "s"}`}</title>
                  </rect>
                  {labelled(i) ? (
                    <text x={x + barW / 2} y={H - 8} textAnchor="middle" fontSize="12" fill="currentColor" className="text-muted">
                      {short ? weekday(d.date) : monthDay(d.date)}
                    </text>
                  ) : null}
                </g>
              );
            })}
          </svg>
        ) : null}
      </div>
      <table className="sr-only">
        <caption>Daily spend, last {n} days</caption>
        <thead>
          <tr>
            <th scope="col">Day</th>
            <th scope="col">Spend</th>
            <th scope="col">Calls</th>
          </tr>
        </thead>
        <tbody>
          {daily.map((d, i) => (
            <tr key={d.date}>
              <th scope="row">
                {d.date}
                {i === n - 1 ? " (today)" : ""}
              </th>
              <td>{formatUsd(d.costUsd)}</td>
              <td>{d.calls}</td>
            </tr>
          ))}
        </tbody>
      </table>
    </figure>
  );
}
