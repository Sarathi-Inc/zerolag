"use client";

import { useRef, useState } from "react";
import { errorMessage } from "@/lib/api";
import { reviewSuggestion, type ReviewResult, type Suggestion } from "@/lib/knowledge";
import { Button } from "@/components/ui/button";

export const NO_SUGGESTIONS = "No suggestions yet. Zerolag suggests new types as you add documents.";

/** "Re-reading N documents." after an accepted suggestion; empty when none were queued. */
export function requeuedLine(result: Pick<ReviewResult, "requeued">): string | null {
  const n = result.requeued?.length ?? 0;
  if (n === 0) return null;
  return `Re-reading ${n} ${n === 1 ? "document" : "documents"}.`;
}

/** Each document that could not be re-read, with the server's sentence. */
export function notRequeuedLines(result: Pick<ReviewResult, "not_requeued">): string[] {
  return (result.not_requeued ?? []).map((d) => `${d.filename}: ${d.reason}`);
}

const selectClass =
  "h-9 rounded-input border border-input bg-surface px-2 text-[13px] text-text focus-visible:outline-none focus-visible:ring-2 focus-visible:ring-primary";

function SuggestionRow({
  s,
  typeNames,
  onReviewed,
}: {
  s: Suggestion;
  typeNames: string[];
  onReviewed: (result: ReviewResult) => void;
}) {
  const [busy, setBusy] = useState(false);
  const [error, setError] = useState<string | null>(null);
  const [source, setSource] = useState("");
  const [target, setTarget] = useState("");
  const isRelation = s.kind === "relation";
  const inFlight = useRef(false);

  async function review(action: "accept" | "reject") {
    if (inFlight.current) return;
    inFlight.current = true;
    setBusy(true);
    setError(null);
    try {
      onReviewed(await reviewSuggestion(s.id, action, isRelation && action === "accept" ? { source, target } : undefined));
    } catch (err) {
      setError(errorMessage(err));
      inFlight.current = false;
      setBusy(false);
    }
  }

  return (
    <li className="rounded-card border border-border bg-surface p-4">
      <div className="flex flex-wrap items-center gap-x-3 gap-y-2">
        <div className="min-w-0 flex-1">
          <p className="text-[15px] font-medium text-text">
            {s.label}
            <span className="ml-2 text-[13px] font-normal text-muted">
              {isRelation ? "relationship" : "type"} · seen {s.count} {s.count === 1 ? "time" : "times"}
            </span>
          </p>
          {s.examples.length > 0 ? (
            <p className="mt-1 text-[13px] text-muted">For example: {s.examples.join(", ")}</p>
          ) : null}
        </div>
        <div className="flex shrink-0 gap-2">
          <Button
            size="sm"
            variant="secondary"
            disabled={busy}
            aria-label={`Reject ${s.label}`}
            onClick={() => review("reject")}
          >
            Reject
          </Button>
          <Button
            size="sm"
            disabled={busy || (isRelation && (!source || !target))}
            aria-label={`Accept ${s.label}`}
            onClick={() => review("accept")}
          >
            Accept
          </Button>
        </div>
      </div>
      {isRelation ? (
        <div className="mt-3 flex flex-wrap items-center gap-2 text-[13px] text-muted">
          <select aria-label={`From type for ${s.label}`} className={selectClass} value={source} onChange={(e) => setSource(e.target.value)}>
            <option value="">From type</option>
            {typeNames.map((n) => (
              <option key={n}>{n}</option>
            ))}
          </select>
          <span aria-hidden="true">—{s.label}→</span>
          <select aria-label={`To type for ${s.label}`} className={selectClass} value={target} onChange={(e) => setTarget(e.target.value)}>
            <option value="">To type</option>
            {typeNames.map((n) => (
              <option key={n}>{n}</option>
            ))}
          </select>
        </div>
      ) : null}
      {error ? (
        <p role="alert" className="mt-2 text-[13px] text-danger">
          {error}
        </p>
      ) : null}
    </li>
  );
}

export function Suggestions({
  suggestions,
  typeNames,
  onReviewed,
}: {
  suggestions: Suggestion[];
  typeNames: string[];
  onReviewed: (result: ReviewResult) => void;
}) {
  const open = suggestions.filter((s) => s.status === "open");
  if (open.length === 0) return <p className="text-[14px] text-muted">{NO_SUGGESTIONS}</p>;
  return (
    <ul aria-label="Suggestions" className="flex flex-col gap-2">
      {open.map((s) => (
        <SuggestionRow key={s.id} s={s} typeNames={typeNames} onReviewed={onReviewed} />
      ))}
    </ul>
  );
}
