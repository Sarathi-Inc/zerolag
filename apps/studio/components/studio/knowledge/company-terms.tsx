"use client";

import { useEffect, useState } from "react";
import Link from "next/link";
import { getOntology, listSuggestions } from "@/lib/knowledge";
import { Button } from "@/components/ui/button";
import { Skeleton } from "@/components/ui/skeleton";
import { plural, termsSummary, type TermsSummary } from "./collections";

/** Today's ontology in brief: how many terms, a few of them, and suggestions to review. The detail
 *  page (/knowledge/ontology) stays where they are changed. */
export function CompanyTerms() {
  const [summary, setSummary] = useState<TermsSummary | null>(null);
  const [failed, setFailed] = useState(false);

  useEffect(() => {
    let live = true;
    Promise.all([getOntology(), listSuggestions().catch(() => [])]).then(
      ([state, suggestions]) => live && setSummary(termsSummary(state, suggestions)),
      () => live && setFailed(true),
    );
    return () => {
      live = false;
    };
  }, []);

  return (
    <section aria-labelledby="terms-h" className="mt-10">
      <div className="flex flex-wrap items-baseline justify-between gap-x-4 gap-y-1">
        <h2 id="terms-h" className="text-xl font-semibold text-text">
          Company terms
        </h2>
        <span className="text-[13px] text-muted">So agents read your documents the way your team talks</span>
      </div>
      <div className="mt-3 flex flex-wrap items-center justify-between gap-x-8 gap-y-4 rounded-card border border-border bg-surface p-4 sm:p-5">
        {failed ? (
          <p className="text-[14px] text-muted">Company terms couldn&apos;t load. Open them to try again.</p>
        ) : !summary ? (
          <Skeleton className="h-12 w-full max-w-md rounded-input" />
        ) : (
          <div className="min-w-0 flex-[1_1_320px] text-[14.5px] text-muted">
            <p>
              <b className="font-semibold text-text">{plural(summary.count, "term")}</b> in the version in use. Zerolag
              uses them to understand what your documents talk about.
            </p>
            {summary.chips.length ? (
              <ul aria-label="Some of the terms" className="mt-3 flex flex-wrap gap-2">
                {summary.chips.map((c) => (
                  <li key={c} className="rounded-full bg-surface-muted px-3 py-1 text-[13px] text-text">
                    {c}
                  </li>
                ))}
                {summary.more ? (
                  <li className="rounded-full bg-surface-muted px-3 py-1 text-[13px] text-muted">+{summary.more}</li>
                ) : null}
              </ul>
            ) : null}
          </div>
        )}
        <div className="flex items-center gap-3">
          {summary && summary.suggestions > 0 ? (
            <span className="inline-flex h-6 items-center rounded-full bg-primary-soft px-2.5 text-[12.5px] font-medium text-primary-ink">
              {plural(summary.suggestions, "suggestion")}
            </span>
          ) : null}
          <Button asChild variant="secondary" size="sm">
            <Link href="/knowledge/ontology" aria-label="Review company terms">
              Review
            </Link>
          </Button>
        </div>
      </div>
    </section>
  );
}
