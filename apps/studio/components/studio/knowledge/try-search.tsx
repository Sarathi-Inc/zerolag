"use client";

import { useState } from "react";
import { Search } from "lucide-react";
import { errorMessage } from "@/lib/api";
import type { SearchResult } from "@/lib/knowledge";
import { Citation } from "@/components/studio/citation";
import { Button } from "@/components/ui/button";
import { Input } from "@/components/ui/input";
import { passageDate, passageSource, REFUSED } from "./doc-status";

const NO_READY = "There are no ready documents in this knowledge base yet.";

/** Ask a question and see what would be found, with where it came from. No model reply. */
export function TrySearch({
  search,
  hasReady,
  level = 2,
  title = "Try it",
  description = "Ask a question to see what Zerolag would find in these documents.",
}: {
  search: (query: string) => Promise<SearchResult>;
  /** Its heading's level: 3 when it sits under a page section's h2 (an agent's Setup). */
  level?: 2 | 3;
  /** False when the base has no ready documents: an empty answer then says so. */
  hasReady?: boolean;
  /** The heading (its region's name) and the line under it. */
  title?: string;
  description?: string;
}) {
  const [query, setQuery] = useState("");
  const [busy, setBusy] = useState(false);
  const [result, setResult] = useState<SearchResult | null>(null);
  const [error, setError] = useState<string | null>(null);

  async function submit(e: React.FormEvent) {
    e.preventDefault();
    const q = query.trim();
    if (!q || busy) return;
    setBusy(true);
    setError(null);
    try {
      setResult(await search(q));
    } catch (err) {
      setResult(null);
      setError(errorMessage(err));
    } finally {
      setBusy(false);
    }
  }

  const Heading = level === 3 ? "h3" : "h2";
  const empty = result && (result.refused || result.passages.length === 0);
  return (
    <section aria-labelledby="try-it-title">
      <Heading id="try-it-title" className="text-xl font-semibold text-text">
        {title}
      </Heading>
      <p className="mt-1 text-[15px] text-muted">{description}</p>
      <form onSubmit={submit} className="mt-3 flex gap-2">
        <Input
          aria-label="Question"
          value={query}
          placeholder="For example, what is our refund policy?"
          autoComplete="off"
          onChange={(e) => setQuery(e.target.value)}
        />
        <Button type="submit" disabled={busy || !query.trim()}>
          <Search aria-hidden="true" /> {busy ? "Searching…" : "Search"}
        </Button>
      </form>
      <div aria-live="polite" className="mt-3">
        {error ? (
          <p role="alert" className="text-[13px] text-danger">
            {error}
          </p>
        ) : empty ? (
          <p className="text-[15px] text-muted">{hasReady === false ? NO_READY : REFUSED}</p>
        ) : result ? (
          <ol className="flex flex-col gap-3">
            {result.passages.map((p, i) => {
              const date = passageDate(p);
              return (
                <li key={i} className="rounded-card border border-border bg-surface p-4">
                  <div className="flex flex-wrap items-center gap-2">
                    <Citation source={passageSource(p)} />
                    {date ? <span className="text-[13px] text-muted">{date}</span> : null}
                  </div>
                  <p className="mt-2 text-[14px] whitespace-pre-wrap text-text">{p.text}</p>
                </li>
              );
            })}
          </ol>
        ) : null}
      </div>
    </section>
  );
}
