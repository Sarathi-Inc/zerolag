"use client";

import { useEffect, useState } from "react";
import { Hourglass } from "lucide-react";
import { getCapabilities, type Capabilities } from "@/lib/data/capabilities";
import { Skeleton } from "@/components/ui/skeleton";
import { LATER_LEVELS, type LaterArea } from "@/lib/later-levels";

/**
 * Calm, honest panel for a feature beyond Level 1: what Zerolag can build today
 * (straight from the API) and what is not available yet. Deliberately no primary action.
 */
export function LaterLevel({ area }: { area: LaterArea }) {
  const { feature, level } = LATER_LEVELS[area];
  const [caps, setCaps] = useState<Capabilities | null>(null);
  const [failed, setFailed] = useState(false);

  useEffect(() => {
    let live = true;
    getCapabilities().then(
      (c) => live && setCaps(c),
      () => live && setFailed(true),
    );
    return () => {
      live = false;
    };
  }, []);

  return (
    <section
      aria-labelledby="later-level-h"
      className="mx-auto w-full max-w-2xl rounded-card border border-border bg-surface px-6 py-10 sm:px-10"
    >
      <span className="flex size-12 items-center justify-center rounded-card bg-primary-soft text-primary">
        <Hourglass className="size-6" aria-hidden="true" />
      </span>
      <h2 id="later-level-h" className="mt-4 text-xl font-semibold text-text">
        {feature} are coming in {level}
      </h2>
      <p className="mt-3 text-[15px] text-muted">Right now Zerolag can build:</p>
      {caps ? (
        <>
          <ul className="mt-2 flex flex-col gap-2 text-[15px] text-text" aria-label="What Zerolag can build">
            {[caps.can_build, caps.tools, caps.knowledge, caps.employees, caps.checked, caps.use, caps.history, caps.memory].filter(Boolean).map((line) => (
              <li key={line} className="flex gap-2">
                <span aria-hidden="true" className="mt-2.5 size-1.5 shrink-0 rounded-full bg-primary" />
                <span>{line}</span>
              </li>
            ))}
          </ul>
          {caps.models.length ? (
            <p className="mt-4 text-[15px] text-text">
              <span className="text-muted">Models: </span>
              {caps.models.join(", ")}
            </p>
          ) : null}
          <h3 className="mt-8 text-[13px] font-medium tracking-wide text-muted uppercase">Not yet</h3>
          <ul className="mt-2 flex flex-col divide-y divide-border text-[15px]" aria-label="Not yet available">
            {caps.not_yet.map((n) => (
              <li key={n.feature} className="flex items-baseline justify-between gap-4 py-2 text-muted">
                <span>{n.feature}</span>
                <span className="shrink-0 text-[13px]">{n.level}</span>
              </li>
            ))}
          </ul>
        </>
      ) : failed ? (
        <p className="mt-2 text-[15px] text-muted">
          Couldn&apos;t load the list just now. Reload the page to try again.
        </p>
      ) : (
        <div className="mt-3 flex flex-col gap-2" aria-busy="true">
          <span className="sr-only">Loading what Zerolag can build…</span>
          <Skeleton className="h-5 w-full" />
          <Skeleton className="h-5 w-5/6" />
          <Skeleton className="h-5 w-4/6" />
        </div>
      )}
    </section>
  );
}
