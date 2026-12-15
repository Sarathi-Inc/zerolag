"use client";

import { useEffect, useRef, useState } from "react";
import Link from "next/link";
import { useRouter, useSearchParams } from "next/navigation";
import { ChevronLeft, ChevronRight, Search } from "lucide-react";
import { listThreads, threadHref, type ThreadPage, type ThreadState, type ThreadSummary } from "@/lib/assistant";
import { HISTORY_PER, groupByDay, historyHref, pageParam, relativeTime, stateLabel } from "@/lib/delegate";
import { Button } from "@/components/ui/button";
import { Skeleton } from "@/components/ui/skeleton";
import { cn } from "@/lib/utils";

export const HISTORY_EMPTY = "Nothing yet. Tasks you hand over show up here.";
export const HISTORY_FAILED = "History couldn't load. Try again.";
export const SEARCH_DEBOUNCE_MS = 300;

const DOT: Record<ThreadState, string> = {
  done: "bg-success",
  asking: "bg-warning",
  waiting: "bg-warning",
  working: "bg-primary motion-safe:animate-pulse",
  stopped: "bg-ink-3",
  error: "bg-danger",
  idle: "bg-border",
};

/** A task's state as a small chip: a coloured dot and the words. */
export function StateChip({ state }: { state: ThreadState | undefined }) {
  return (
    <span className="inline-flex h-[22px] shrink-0 items-center gap-1.5 rounded-full border border-border px-2 text-[12px] font-medium whitespace-nowrap text-muted">
      <span aria-hidden="true" className={cn("size-1.5 rounded-full", DOT[state ?? "idle"])} />
      {stateLabel(state)}
    </span>
  );
}

function Row({ t, now }: { t: ThreadSummary; now: Date }) {
  return (
    <li>
      <Link
        href={threadHref(t.id)}
        className="flex flex-col gap-1.5 px-5 py-3.5 hover:bg-surface-muted focus-visible:ring-2 focus-visible:ring-primary focus-visible:outline-none focus-visible:ring-inset sm:flex-row sm:items-center sm:gap-4"
      >
        <span className="min-w-0 flex-1 truncate text-[15px] font-medium tracking-[-0.01em] text-text">
          {t.title.trim() || "Untitled task"}
        </span>
        <span className="flex flex-wrap items-center gap-2">
          <StateChip state={t.state} />
          {t.outside ? (
            <span className="inline-flex h-[22px] items-center rounded-full bg-surface-muted px-2 text-[12px] font-medium text-muted">
              {t.source || "From outside"}
            </span>
          ) : null}
          {t.private ? (
            <span className="inline-flex h-[22px] items-center rounded-full bg-surface-muted px-2 text-[12px] font-medium text-muted">
              Private
            </span>
          ) : null}
          <time
            dateTime={t.updated_at}
            className="font-mono text-[12px] font-medium whitespace-nowrap text-ink-3 sm:min-w-[84px] sm:text-right"
          >
            {relativeTime(t.updated_at, now)}
          </time>
        </span>
      </Link>
    </li>
  );
}

function Loading() {
  return (
    <div aria-busy="true" className="overflow-hidden rounded-card border border-border bg-surface">
      {Array.from({ length: 6 }, (_, i) => (
        <div key={i} className="flex items-center gap-4 border-b border-border px-5 py-4 last:border-b-0">
          <Skeleton className="h-4 flex-1" />
          <Skeleton className="h-4 w-20" />
          <Skeleton className="hidden h-4 w-16 sm:block" />
        </div>
      ))}
    </div>
  );
}

export interface HistoryViewProps {
  /** what's typed in the search box */
  text: string;
  onText: (text: string) => void;
  /** the search the shown page is for */
  q: string;
  /** the loaded page; null while loading */
  data: ThreadPage | null;
  failed: boolean;
  onRetry: () => void;
  onPage: (page: number) => void;
  now: Date;
}

/** Every task handed to Delegate, newest first, grouped by day, a page at a time. */
export function HistoryListView({ text, onText, q, data, failed, onRetry, onPage, now }: HistoryViewProps) {
  const pages = data ? Math.max(1, Math.ceil(data.total / data.per)) : 1;
  return (
    <div className="flex flex-col gap-6">
      <header>
        <p className="font-mono text-[12.5px] font-medium text-ink-3">
          <Link href="/delegate" className="hover:text-text hover:underline">
            Delegate
          </Link>
        </p>
        <h1 className="mt-2 text-[30px] leading-[1.08] font-bold tracking-[-0.04em] text-text md:text-[38px]">History</h1>
        <p className="mt-3 max-w-[62ch] text-[16px] text-pretty text-muted">
          Every task you&apos;ve handed to Delegate. Open one to see it or carry on.
        </p>
      </header>

      <div role="search" className="relative w-full max-w-[520px]">
        <Search aria-hidden="true" className="pointer-events-none absolute top-1/2 left-3.5 size-4 -translate-y-1/2 text-ink-3" />
        <input
          type="search"
          aria-label="Search your tasks"
          placeholder="Search your tasks"
          value={text}
          maxLength={200}
          onChange={(e) => onText(e.target.value)}
          className="h-11 w-full rounded-input border border-border bg-surface pr-3 pl-10 text-[15px] text-text outline-none placeholder:text-ink-3 focus-visible:border-primary focus-visible:ring-2 focus-visible:ring-primary/30"
        />
      </div>

      {failed ? (
        <div role="alert" className="flex flex-col items-start gap-3 rounded-card border border-border bg-surface p-5">
          <p className="text-[15px] text-text">{HISTORY_FAILED}</p>
          <Button variant="secondary" size="sm" onClick={onRetry}>
            Retry
          </Button>
        </div>
      ) : !data ? (
        <Loading />
      ) : data.total === 0 ? (
        <div className="flex flex-col items-start gap-3 rounded-card border border-border bg-surface p-5">
          {q ? (
            <p className="text-[15px] break-words text-muted">No tasks match “{q}”.</p>
          ) : (
            <>
              <p className="text-[15px] text-muted">{HISTORY_EMPTY}</p>
              <Link href="/delegate" className="text-[14px] font-semibold text-primary-ink underline-offset-[3px] hover:underline">
                Hand something over
              </Link>
            </>
          )}
        </div>
      ) : (
        <>
          <div className="overflow-hidden rounded-card border border-border bg-surface">
            {groupByDay(data.threads, now).map((g, i) => (
              <section key={g.label} aria-labelledby={`dg-hist-${i}`} className="border-t border-border first:border-t-0">
                <h2 id={`dg-hist-${i}`} className="px-5 pt-4 pb-1 font-mono text-[12px] font-semibold text-ink-3">
                  {g.label}
                </h2>
                <ul className="flex flex-col divide-y divide-border">
                  {g.threads.map((t) => (
                    <Row key={t.id} t={t} now={now} />
                  ))}
                </ul>
              </section>
            ))}
          </div>
          <nav aria-label="Pages" className="flex items-center justify-between gap-3">
            <Button variant="secondary" size="sm" disabled={data.page <= 1} onClick={() => onPage(data.page - 1)}>
              <ChevronLeft aria-hidden="true" /> Previous
            </Button>
            <span className="font-mono text-[12.5px] font-medium text-ink-3">
              Page {data.page} of {pages}
            </span>
            <Button variant="secondary" size="sm" disabled={data.page >= pages} onClick={() => onPage(data.page + 1)}>
              Next <ChevronRight aria-hidden="true" />
            </Button>
          </nav>
        </>
      )}
    </div>
  );
}

/** The History page: the search and the page live in the URL (`?q=`, `?page=`). */
export function HistoryList() {
  const router = useRouter();
  const params = useSearchParams();
  const q = params.get("q")?.trim() ?? "";
  const page = pageParam(params.get("page"));
  const [text, setText] = useState(q);
  const [loaded, setLoaded] = useState<{ data: ThreadPage; now: Date; key: string } | null>(null);
  const [failedKey, setFailedKey] = useState<string | null>(null);
  const [attempt, setAttempt] = useState(0);
  const typed = useRef(false);
  const key = `${q}|${page}|${attempt}`;

  // The box follows the URL (back and forward), unless the person is typing.
  useEffect(() => {
    if (!typed.current) setText(q);
  }, [q]);

  // Typing searches after a pause, from page 1.
  useEffect(() => {
    if (!typed.current) return;
    if (text.trim() === q) {
      // Typed back to the current search: nothing to do, and Back/Forward drive the box again.
      typed.current = false;
      return;
    }
    const t = window.setTimeout(() => {
      typed.current = false;
      router.replace(historyHref(text, 1));
    }, SEARCH_DEBOUNCE_MS);
    return () => window.clearTimeout(t);
  }, [text, q, router]);

  useEffect(() => {
    let live = true;
    listThreads({ page, per: HISTORY_PER, q }).then(
      (data) => {
        if (!live) return;
        const last = Math.max(1, Math.ceil(data.total / data.per));
        // A page past the end (tasks were removed, or an old link): show the last one.
        if (page > last) router.replace(historyHref(q, last));
        else setLoaded({ data, now: new Date(), key });
      },
      () => live && setFailedKey(key),
    );
    return () => {
      live = false;
    };
  }, [q, page, key, router]);

  const data = loaded?.key === key ? loaded.data : null;
  return (
    <HistoryListView
      text={text}
      onText={(v) => {
        typed.current = true;
        setText(v);
      }}
      q={q}
      data={data}
      failed={failedKey === key}
      onRetry={() => setAttempt((n) => n + 1)}
      onPage={(p) => {
        router.push(historyHref(q, p));
        window.scrollTo({ top: 0 });
      }}
      now={loaded?.now ?? new Date()}
    />
  );
}
