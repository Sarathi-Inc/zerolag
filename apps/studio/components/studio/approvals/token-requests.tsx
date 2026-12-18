"use client";

import { useEffect, useState } from "react";
import { errorMessage } from "@/lib/api";
import { relativeTime } from "@/lib/delegate";
import {
  REQUEST_STATUS_WORDS,
  decideTokenRequest,
  isOpenRequest,
  listOpenTokenRequests,
  type TokenRequest,
} from "@/lib/token-requests";
import { Button } from "@/components/ui/button";

const POLL_MS = 3000;

/** The cards, presentation only: nothing at all when no request is open. */
export function TokenRequestsView({
  requests,
  busy,
  onDecide,
  error,
}: {
  requests: TokenRequest[];
  busy: string | null;
  onDecide: (id: string, approve: boolean) => void;
  error?: string | null;
}) {
  const open = requests.filter(isOpenRequest);
  if (!open.length) return null;
  const now = new Date();
  return (
    <section aria-labelledby="from-ai-tools" className="flex flex-col gap-3">
      <h2 id="from-ai-tools" className="text-[17px] font-semibold text-text">
        From your AI tools
      </h2>
      {error ? (
        <p role="alert" className="text-[13px] text-danger">
          {error}
        </p>
      ) : null}
      <ul className="flex flex-col gap-3">
        {open.map((r) => (
          <li key={r.id} className="flex flex-col gap-2 rounded-card border border-border bg-surface p-4">
            <div className="flex flex-wrap items-center justify-between gap-2">
              <p className="font-medium text-text">{r.token ?? "An AI tool"}</p>
              {r.stale ? (
                <span className="inline-flex h-6 items-center rounded-full bg-surface-muted px-2.5 text-xs font-medium text-danger">
                  Out of date
                </span>
              ) : r.status === "approving" ? (
                <span className="text-[13px] text-muted">{REQUEST_STATUS_WORDS.approving}</span>
              ) : null}
            </div>
            <p className="text-[15px] text-text">{r.summary}</p>
            <p className="text-[13px] text-muted">
              {r.agent.name ?? "An agent"}
              {r.created_at ? ` · ${relativeTime(r.created_at, now)}` : ""}
            </p>
            {r.changes?.length ? (
              <div className="text-[13px] text-text">
                <p className="font-medium">What changes:</p>
                <ul className="list-disc pl-5">
                  {r.changes.map((c) => (
                    <li key={c}>{c}</li>
                  ))}
                </ul>
              </div>
            ) : null}
            {r.status === "pending" ? (
              <div className="flex gap-2">
                {r.stale ? null : (
                  <Button size="sm" disabled={busy === r.id} onClick={() => onDecide(r.id, true)}>
                    Approve
                  </Button>
                )}
                <Button variant="secondary" size="sm" disabled={busy === r.id} onClick={() => onDecide(r.id, false)}>
                  Decline
                </Button>
              </div>
            ) : null}
          </li>
        ))}
      </ul>
    </section>
  );
}

/** Loads the open requests, keeps them fresh, and answers them. After a decision the card shows
 *  its result or error sentence until the next refresh drops it. */
export function TokenRequests() {
  const [requests, setRequests] = useState<TokenRequest[]>([]);
  const [busy, setBusy] = useState<string | null>(null);
  const [error, setError] = useState<string | null>(null);
  const [decided, setDecided] = useState<TokenRequest[]>([]);

  useEffect(() => {
    let live = true;
    const load = () =>
      listOpenTokenRequests().then(
        (l) => live && setRequests(l),
        () => {},
      );
    void load();
    const t = setInterval(load, POLL_MS);
    return () => {
      live = false;
      clearInterval(t);
    };
  }, []);

  const decide = (id: string, approve: boolean) => {
    setBusy(id);
    setError(null);
    decideTokenRequest(id, approve)
      .then((r) => {
        setRequests((l) => l.filter((x) => x.id !== id));
        setDecided((d) => [r, ...d.filter((x) => x.id !== id)]);
      })
      .catch((e) => setError(errorMessage(e, "Couldn't send your answer — try again.")))
      .finally(() => setBusy(null));
  };

  return (
    <>
      <TokenRequestsView requests={requests} busy={busy} onDecide={decide} error={error} />
      {decided.length ? (
        <ul aria-label="Just answered" className="flex flex-col gap-2">
          {decided.map((r) => (
            <li key={r.id} className="rounded-card border border-border bg-surface px-4 py-3 text-[13px]">
              <span className="font-medium text-text">{r.token ?? "An AI tool"}</span> · {r.summary} ·{" "}
              {REQUEST_STATUS_WORDS[r.status] ?? r.status}
              {r.error ? <span className="block text-danger">{r.error}</span> : null}
            </li>
          ))}
        </ul>
      ) : null}
    </>
  );
}
