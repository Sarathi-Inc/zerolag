"use client";

import Link from "next/link";
import { feedHref, feedText, openNotice, type FeedItem } from "@/lib/home";

const TIME = new Intl.DateTimeFormat("en-GB", { hour: "2-digit", minute: "2-digit", hour12: false });
const DAY = new Intl.DateTimeFormat("en-GB", { weekday: "short" });

function when(iso: string): string {
  const d = new Date(iso);
  const sameDay = d.toDateString() === new Date().toDateString();
  return sameDay ? TIME.format(d) : `${DAY.format(d)} ${TIME.format(d)}`;
}

function initials(name: string | null): string {
  if (!name) return "·";
  const words = name.split(/\s+/).filter(Boolean);
  return ((words[0]?.[0] ?? "") + (words[1]?.[0] ?? "")).toUpperCase() || "·";
}

/** What the team did in the last 7 days, newest first (at most 30 rows, from the API). */
export function RecentActivity({ feed }: { feed: FeedItem[] }) {
  return (
    <section aria-labelledby="recent-h">
      <h2 id="recent-h" className="mb-3.5 text-[17px] font-bold tracking-tight text-text">
        Recent activity
      </h2>
      {feed.length === 0 ? (
        <p className="text-[13.5px] text-muted">Nothing in the last 7 days. What your team does shows up here.</p>
      ) : (
        <ol
          aria-labelledby="recent-h"
          className="relative grid gap-[18px] before:absolute before:top-2 before:bottom-2 before:left-[10.5px] before:w-px before:bg-border"
        >
          {feed.map((item, i) => (
            <li
              key={`${item.at}-${item.kind}-${item.notice_id ?? item.thread_id ?? item.agent_id ?? i}`}
              className="relative grid grid-cols-[22px_minmax(0,1fr)] gap-3 text-[13.5px] leading-[1.45]"
            >
              <span
                aria-hidden="true"
                className="grid size-[22px] place-items-center rounded-full bg-primary-soft text-[9px] font-bold text-text shadow-[0_0_0_3px_var(--background)]"
              >
                {initials(item.agent_name)}
              </span>
              <p>
                <time dateTime={item.at} className="mb-0.5 block font-mono text-[11.5px] font-medium text-ink-3">
                  {when(item.at)}
                </time>
                <Link
                  href={feedHref(item)}
                  onClick={item.notice_id ? () => openNotice(item.notice_id) : undefined}
                  className="text-text hover:underline focus-visible:ring-2 focus-visible:ring-primary focus-visible:outline-none"
                >
                  {feedText(item)}
                </Link>
              </p>
            </li>
          ))}
        </ol>
      )}
    </section>
  );
}
