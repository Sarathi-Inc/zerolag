"use client";

import { useEffect, useRef, useState } from "react";
import Link from "next/link";
import { errorMessage } from "@/lib/api";
import { relativeTime } from "@/lib/delegate";
import {
  REQUEST_STATUS_WORDS,
  connectionRequestHref,
  createPoller,
  decideTokenRequest,
  isConnectionRequest,
  isOpenRequest,
  listOpenTokenRequests,
  type TokenRequest,
  type UseTokenTerms,
} from "@/lib/token-requests";
import { Button } from "@/components/ui/button";

/** What a new use token would be allowed: its name (the AI tool's words, quoted), its daily
 *  cap, its expiry and whether it may answer approvals. */
function UseTokenTermsView({ terms }: { terms: UseTokenTerms }) {
  return (
    <dl className="grid grid-cols-[auto_1fr] gap-x-3 gap-y-1 text-[13px]">
      {terms.name ? (
        <>
          <dt className="text-muted">Name</dt>
          <dd className="text-text">
            “{terms.name}” <span className="text-muted">(from the AI tool)</span>
          </dd>
        </>
      ) : null}
      {terms.daily_cap_usd ? (
        <>
          <dt className="text-muted">Daily cap</dt>
          <dd className="text-text">${terms.daily_cap_usd} a day</dd>
        </>
      ) : null}
      {terms.expires_in_days ? (
        <>
          <dt className="text-muted">Expires</dt>
          <dd className="text-text">in {terms.expires_in_days} days</dd>
        </>
      ) : null}
      <dt className="text-muted">Approvals</dt>
      <dd className="text-text">
        {terms.approve ? "Can answer its tasks' approvals" : "Can't answer approvals"}
      </dd>
    </dl>
  );
}

/** The cards, presentation only: nothing at all when no request is open. */
export function TokenRequestsView({
  requests,
  busy,
  onDecide,
  error,
}: {
  requests: TokenRequest[];
  busy: ReadonlySet<string>;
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
            {r.use_token ? <UseTokenTermsView terms={r.use_token} /> : null}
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
                {r.stale ? null : isConnectionRequest(r) ? (
                  // connecting happens on the Connections page, where the person adds any key
                  <Button size="sm" asChild>
                    <Link href={connectionRequestHref(r.id)}>Open in Connections</Link>
                  </Button>
                ) : (
                  <Button size="sm" disabled={busy.has(r.id)} onClick={() => onDecide(r.id, true)}>
                    Approve
                  </Button>
                )}
                <Button variant="secondary" size="sm" disabled={busy.has(r.id)} onClick={() => onDecide(r.id, false)}>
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

/** Loads the open requests, keeps them fresh (gently: see `createPoller`), and answers them.
 *  After a decision the card shows its result or error sentence. */
export function TokenRequests() {
  const [requests, setRequests] = useState<TokenRequest[]>([]);
  const [busy, setBusy] = useState<ReadonlySet<string>>(new Set());
  const [error, setError] = useState<string | null>(null);
  const [decided, setDecided] = useState<TokenRequest[]>([]);
  const poller = useRef<ReturnType<typeof createPoller> | null>(null);
  const shown = useRef<TokenRequest[]>([]);
  useEffect(() => {
    shown.current = requests;
  });

  useEffect(() => {
    const p = createPoller({
      load: listOpenTokenRequests,
      onList: setRequests,
      isHidden: () => document.hidden,
    });
    poller.current = p;
    p.start();
    const onVisible = () => p.wake();
    document.addEventListener("visibilitychange", onVisible);
    return () => {
      p.stop();
      document.removeEventListener("visibilitychange", onVisible);
    };
  }, []);

  const decide = (id: string, approve: boolean) => {
    const card = shown.current.find((x) => x.id === id);
    setBusy((b) => new Set(b).add(id));
    setError(null);
    poller.current?.bump();
    decideTokenRequest(id, approve)
      .then((r) => {
        poller.current?.bump();
        setRequests((l) => l.filter((x) => x.id !== id));
        // the answer leaves out the token and the agent's name: keep the card's
        setDecided((d) => [{ ...r, token: card?.token ?? r.token, agent: card?.agent ?? r.agent }, ...d.filter((x) => x.id !== id)]);
      })
      .catch((e) => setError(errorMessage(e, "Couldn't send your answer — try again.")))
      .finally(() =>
        setBusy((b) => {
          const n = new Set(b);
          n.delete(id);
          return n;
        }),
      );
  };

  return (
    <>
      <TokenRequestsView requests={requests} busy={busy} onDecide={decide} error={error} />
      {decided.length ? (
        <ul aria-label="Just answered" className="flex flex-col gap-2">
          {decided.map((r) => (
            <li key={r.id} className="rounded-card border border-border bg-surface px-4 py-3 text-[13px]">
              <span className="font-medium text-text">{r.token ?? "An AI tool"}</span> · {r.summary}
              {r.agent?.name ? ` · ${r.agent.name}` : ""} · {REQUEST_STATUS_WORDS[r.status] ?? r.status}
              {r.error ? <span className="block text-danger">{r.error}</span> : null}
            </li>
          ))}
        </ul>
      ) : null}
    </>
  );
}
