"use client";

import { useState } from "react";
import Link from "next/link";
import { toast } from "sonner";
import { errorMessage } from "@/lib/api";
import { revertToVersion } from "@/lib/data";
import { feedHref, feedText, openNotice, type FeedItem } from "@/lib/home";
import { ConfirmDialog } from "@/components/studio/confirm-dialog";
import { undoQuestion } from "@/components/studio/release-watch";
import { Button } from "@/components/ui/button";

/** Undo a release the agent made by itself: the same revert as Go back, to the version it was
 *  released over. */
export async function undoReleased(item: Pick<FeedItem, "agent_id" | "undo_to">) {
  if (!item.agent_id || item.undo_to == null) return;
  return revertToVersion(item.agent_id, item.undo_to);
}

/** Undo on a release made by itself, asked first. */
function UndoRelease({ item }: { item: FeedItem }) {
  const [asking, setAsking] = useState(false);
  const [done, setDone] = useState(false);
  if (item.undo_to == null || !item.agent_id || done) return null;
  return (
    <>
      <Button size="sm" variant="secondary" className="mt-1.5" onClick={() => setAsking(true)}>
        Undo
      </Button>
      <ConfirmDialog
        open={asking}
        onOpenChange={setAsking}
        title={undoQuestion(item.undo_to)}
        description="History is kept: going back is added to the list, and you can switch again."
        confirmLabel="Undo"
        onConfirm={async () => {
          try {
            await undoReleased(item);
            openNotice(item.notice_id);
            setDone(true);
            toast.success(`Went back to v${item.undo_to}.`);
          } catch (e) {
            toast.error(errorMessage(e, "Zerolag couldn't go back — try again."));
          }
        }}
      />
    </>
  );
}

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
              <div>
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
                {item.notice_kind === "released" ? <UndoRelease item={item} /> : null}
              </div>
            </li>
          ))}
        </ol>
      )}
    </section>
  );
}
