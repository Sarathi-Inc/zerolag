"use client";

import { useCallback, useEffect, useState } from "react";
import { Bot } from "lucide-react";
import { errorMessage } from "@/lib/api";
import { connectApp, searchCatalog, type Connection } from "@/lib/connections";
import {
  REQUEST_STATUS_WORDS,
  answerWithConnection,
  decideTokenRequest,
  forgetConnect,
  getTokenRequest,
  pendingConnect,
  rememberConnect,
  type TokenRequest,
} from "@/lib/token-requests";
import { Button } from "@/components/ui/button";
import { Skeleton } from "@/components/ui/skeleton";
import { CustomDialog, type CustomPrefill } from "./custom-dialog";

/** The custom app a request asks for, when it is one (kind, label and address, never a key). */
export function customAsk(r: Pick<TokenRequest, "connection">): CustomPrefill | null {
  const c = r.connection;
  if (!c || c.app || !c.label || !c.address || (c.kind !== "http" && c.kind !== "mcp")) return null;
  return { kind: c.kind, label: c.label, address: c.address };
}

/** The owner's own connections that already answer a catalogue request: active, same app. */
export function matchingConnections(r: Pick<TokenRequest, "connection">, connections: Connection[]): Connection[] {
  const app = r.connection?.app;
  return app ? connections.filter((c) => c.provider === "composio" && c.app === app && c.status === "active") : [];
}

/** A connection request, presentation only. The app's name for a catalogue app is Zerolag's
 *  (from the catalogue); a custom app's name and address are the AI tool's words, so they are
 *  quoted and marked as what it asked for. A stale or decided request shows its state and no
 *  buttons. */
export function ConnectionRequestView({
  request: r,
  appName,
  existing,
  busy,
  error,
  onConnect,
  onUse,
  onAddCustom,
  onDecline,
}: {
  request: TokenRequest;
  /** the catalogue app's name, when known */
  appName: string | null;
  /** the owner's connections that already answer it */
  existing: Connection[];
  busy: boolean;
  error: string | null;
  onConnect: () => void;
  onUse: (c: Connection) => void;
  onAddCustom: () => void;
  onDecline: () => void;
}) {
  const tool = r.token || "An AI tool";
  const agent = r.agent.name || "an agent";
  const own = customAsk(r);
  const app = own ? `“${own.label}”` : appName || r.connection?.app || "an app";
  const open = r.status === "pending" && !r.stale;
  const state = r.stale && r.status === "pending" ? REQUEST_STATUS_WORDS.stale : r.status === "pending" ? null : REQUEST_STATUS_WORDS[r.status];
  return (
    <section aria-labelledby="connection-request-h" className="mt-6 flex flex-col gap-3 rounded-card border border-primary bg-surface p-4">
      <div className="flex items-start gap-3">
        <span aria-hidden="true" className="flex size-9 shrink-0 items-center justify-center rounded-input bg-primary-soft text-primary">
          <Bot className="size-4" />
        </span>
        <div className="min-w-0 flex-1">
          <h2 id="connection-request-h" className="text-[15px] font-semibold break-words text-text">
            {tool} asks to connect {app} for {agent}
          </h2>
          {own ? (
            <>
              <dl className="mt-2 grid grid-cols-[auto_minmax(0,1fr)] gap-x-3 gap-y-1 text-[13px]">
                <dt className="text-muted">Type</dt>
                <dd className="text-text">{own.kind === "http" ? "API key" : "MCP server"}</dd>
                <dt className="text-muted">Address</dt>
                <dd className="font-mono break-all text-text">{own.address}</dd>
              </dl>
              <p className="mt-2 text-[13px] text-muted">
                The name and address came from {tool}. Check them before you add a key; the key stays in Zerolag.
              </p>
            </>
          ) : (
            <p className="mt-1 text-[13px] text-muted">You sign in to the app here; {tool} never sees your sign-in.</p>
          )}
        </div>
      </div>
      {state ? (
        <p role="status" className="text-[13px] font-medium text-text">
          {state}
          {r.error ? <span className="block font-normal text-danger">{r.error}</span> : null}
        </p>
      ) : null}
      {error ? (
        <p role="alert" className="text-[13px] text-danger">
          {error}
        </p>
      ) : null}
      {open ? (
        <div className="flex flex-wrap items-center gap-2">
          {existing.map((c) => (
            <Button key={c.id} size="sm" disabled={busy} aria-label={`Use ${c.label}`} onClick={() => onUse(c)}>
              Use {c.label}
            </Button>
          ))}
          {own ? (
            <Button size="sm" variant={existing.length ? "secondary" : "primary"} disabled={busy} onClick={onAddCustom}>
              Add the key
            </Button>
          ) : (
            <Button size="sm" variant={existing.length ? "secondary" : "primary"} disabled={busy} onClick={onConnect}>
              {`Connect ${appName || r.connection?.app || "the app"}`}
            </Button>
          )}
          <Button size="sm" variant="secondary" disabled={busy} onClick={onDecline}>
            Decline
          </Button>
        </div>
      ) : null}
    </section>
  );
}

/** Loads the request and answers it: Connect starts the app's usual sign-in (and the answer is
 *  sent with the new connection when the person comes back), the custom dialog adds the
 *  person's own app (they type the key), Use answers with a connection they already have, and
 *  Decline declines. `onConnected` hands a new connection to the page's list. */
export function ConnectionRequest({
  requestId,
  connections,
  onConnected,
}: {
  requestId: string;
  connections: Connection[];
  onConnected: (c: Connection) => void;
}) {
  const [request, setRequest] = useState<TokenRequest | null>(null);
  const [failed, setFailed] = useState<string | null>(null);
  const [appName, setAppName] = useState<string | null>(null);
  const [busy, setBusy] = useState(false);
  const [error, setError] = useState<string | null>(null);
  const [adding, setAdding] = useState(false);

  // The answer leaves out the token and the agent's name: keep the shown ones.
  const keep = useCallback(
    (answer: TokenRequest) => setRequest((shown) => (shown ? { ...shown, ...answer, token: shown.token, agent: shown.agent, connection: shown.connection } : answer)),
    [],
  );

  useEffect(() => {
    let live = true;
    getTokenRequest(requestId).then(
      async (r) => {
        if (!live) return;
        setRequest(r);
        const slug = r.connection?.app;
        if (slug) {
          searchCatalog(slug).then(
            (page) => live && setAppName(page.apps.find((a) => a.slug === slug)?.name ?? null),
            () => undefined,
          );
        }
        // Back from the app's sign-in started for this request: answer with that connection.
        const made = pendingConnect(r.id);
        if (!made || r.status !== "pending" || r.stale) return;
        setBusy(true);
        try {
          const answer = await answerWithConnection(r.id, made);
          if (!live) return;
          if (answer) {
            forgetConnect();
            keep(answer);
          } else {
            setError("That sign-in hasn't finished yet. Connect again to finish it.");
          }
        } catch (e) {
          if (live) setError(errorMessage(e, "Couldn't answer the request — try again."));
        } finally {
          if (live) setBusy(false);
        }
      },
      (e) => live && setFailed(errorMessage(e, "Couldn't load this request.")),
    );
    return () => {
      live = false;
    };
  }, [requestId, keep]);

  async function run(step: () => Promise<TokenRequest>) {
    setBusy(true);
    setError(null);
    try {
      keep(await step());
    } catch (e) {
      setError(errorMessage(e, "Couldn't send your answer — try again."));
    } finally {
      setBusy(false);
    }
  }

  async function connect() {
    const slug = request?.connection?.app;
    if (!request || !slug) return;
    setBusy(true);
    setError(null);
    try {
      const { id, redirect_url } = await connectApp(slug);
      rememberConnect(request.id, id);
      window.location.assign(redirect_url);
    } catch (e) {
      setError(errorMessage(e));
      setBusy(false);
    }
  }

  if (failed) {
    return (
      <p role="alert" className="mt-6 rounded-card border border-border bg-surface px-4 py-3 text-[15px] text-danger">
        {failed}
      </p>
    );
  }
  if (!request) return <Skeleton className="mt-6 h-28 rounded-card" />;
  const prefill = customAsk(request);
  return (
    <>
      <ConnectionRequestView
        request={request}
        appName={appName}
        existing={matchingConnections(request, connections)}
        busy={busy}
        error={error}
        onConnect={() => void connect()}
        onUse={(c) => void run(() => decideTokenRequest(request.id, true, c.id))}
        onAddCustom={() => setAdding(true)}
        onDecline={() => void run(() => decideTokenRequest(request.id, false))}
      />
      {prefill ? (
        <CustomDialog
          open={adding}
          onOpenChange={setAdding}
          prefill={prefill}
          onAdded={(c) => {
            onConnected(c);
            void run(() => decideTokenRequest(request.id, true, c.id));
          }}
        />
      ) : null}
    </>
  );
}
