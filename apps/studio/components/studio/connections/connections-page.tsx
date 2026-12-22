"use client";

import { Fragment, useCallback, useEffect, useRef, useState, type ReactNode } from "react";
import Link from "next/link";
import { useRouter, useSearchParams } from "next/navigation";
import { Blocks, CheckCircle2, CloudOff, Plug, Plus, Search, TriangleAlert, X } from "lucide-react";
import { errorMessage } from "@/lib/api";
import { browserEnabled } from "@/lib/browser";
import {
  NOT_SET_UP,
  NOT_SET_UP_HINT,
  accountsNote,
  attentionText,
  attentionTitle,
  canReconnect,
  connectApp,
  disconnectConnection,
  disconnectText,
  flashText,
  kindLabel,
  getSharedConnections,
  listConnections,
  needsAttention,
  parseFlash,
  refreshConnection,
  searchCatalog,
  statusChip,
  type AgentRef,
  type CatalogApp,
  type Connection,
  type SharedConnection,
} from "@/lib/connections";
import { EmptyState } from "@/components/studio/empty-state";
import { PageHeader } from "@/components/studio/page-header";
import { ConfirmDialog } from "@/components/studio/confirm-dialog";
import { StatusChip } from "@/components/studio/status-chip";
import { Button } from "@/components/ui/button";
import { Dialog, DialogContent, DialogDescription, DialogHeader, DialogTitle } from "@/components/ui/dialog";
import { Input } from "@/components/ui/input";
import { Skeleton } from "@/components/ui/skeleton";
import { connectionRequestHref, forgetConnect, pendingConnectRequest, requestParam } from "@/lib/token-requests";
import { ConnectionShareDialog } from "./connection-share-dialog";
import { SharedConnections } from "./shared-connections";
import { ConnectionRequest } from "./connection-request";
import { CustomDialog } from "./custom-dialog";
import { Logins } from "./logins";

function Logo({ name, url }: { name: string; url: string | null }) {
  return url ? (
    // eslint-disable-next-line @next/next/no-img-element
    <img src={url} alt="" className="size-9 shrink-0 rounded-input bg-surface-muted object-contain p-1" />
  ) : (
    <span
      aria-hidden="true"
      className="flex size-9 shrink-0 items-center justify-center rounded-input bg-primary-soft text-[15px] font-semibold text-primary"
    >
      {name.slice(0, 1).toUpperCase()}
    </span>
  );
}

function Section({ id, title, note, children }: { id: string; title: string; note?: string; children: ReactNode }) {
  return (
    <section aria-labelledby={id} className="mt-8">
      <div className="mb-3.5 flex flex-wrap items-baseline justify-between gap-2">
        <h2 id={id} className="text-[17px] font-bold tracking-tight text-text">
          {title}
        </h2>
        {note ? <span className="text-[13px] text-ink-3">{note}</span> : null}
      </div>
      {children}
    </section>
  );
}

/** "Used by A and B" with each name linking to its agent, or "Not used yet". */
function UsedBy({ agents }: { agents: AgentRef[] }) {
  if (agents.length === 0) return <span className="text-ink-3">Not used yet</span>;
  return (
    <span>
      Used by{" "}
      {agents.map((a, i) => (
        <Fragment key={a.agent_id}>
          {i > 0 ? (i === agents.length - 1 ? " and " : ", ") : null}
          <Link href={`/agents/${a.agent_id}`} className="text-text underline-offset-2 hover:underline">
            {a.name}
          </Link>
        </Fragment>
      ))}
    </span>
  );
}

/** The app catalogue: search, then Connect sends the browser to the app's sign-in. */
function Catalogue({ onError }: { onError: (message: string) => void }) {
  const [query, setQuery] = useState("");
  const [apps, setApps] = useState<CatalogApp[] | null>(null);
  const [cursor, setCursor] = useState<string | null>(null);
  const [more, setMore] = useState(false);
  const [connecting, setConnecting] = useState<string | null>(null);
  const seq = useRef(0);

  useEffect(() => {
    const mine = ++seq.current;
    const t = setTimeout(() => {
      searchCatalog(query).then(
        (page) => {
          if (mine !== seq.current) return;
          setApps(page.apps);
          setCursor(page.next_cursor);
        },
        (e) => {
          if (mine !== seq.current) return;
          setApps([]);
          onError(errorMessage(e));
        },
      );
    }, query ? 300 : 0);
    return () => clearTimeout(t);
  }, [query, onError]);

  async function loadMore() {
    setMore(true);
    try {
      const page = await searchCatalog(query, cursor);
      setApps((prev) => [...(prev ?? []), ...page.apps]);
      setCursor(page.next_cursor);
    } catch (e) {
      onError(errorMessage(e));
    } finally {
      setMore(false);
    }
  }

  async function connect(app: CatalogApp) {
    setConnecting(app.slug);
    try {
      const { redirect_url } = await connectApp(app.slug);
      forgetConnect(); // not for an AI tool's request
      window.location.assign(redirect_url);
    } catch (e) {
      onError(errorMessage(e));
      setConnecting(null);
    }
  }

  return (
    <div>
      <div className="relative">
        <Search aria-hidden="true" className="pointer-events-none absolute top-1/2 left-3 size-4 -translate-y-1/2 text-muted" />
        <Input aria-label="Search apps" type="search" placeholder="Search apps, like Gmail or Slack" className="pl-9" value={query} onChange={(e) => setQuery(e.target.value)} />
      </div>
      <div className="mt-4 max-h-[50vh] overflow-y-auto" aria-live="polite">
        {!apps ? (
          <Skeleton className="h-40 rounded-card" />
        ) : apps.length === 0 ? (
          <p className="text-[15px] text-muted">{query ? `No apps match “${query}”.` : "No apps to show right now."}</p>
        ) : (
          <ul aria-label="Apps" className="grid grid-cols-[minmax(0,1fr)] gap-2 sm:grid-cols-2">
            {apps.map((app) => (
              <li key={app.slug} className="flex items-center gap-3 rounded-card border border-border bg-surface p-3">
                <Logo name={app.name} url={app.logo_url} />
                <span className="min-w-0 flex-1">
                  <span className="block truncate text-[15px] font-medium text-text">{app.name}</span>
                  <span className="block truncate text-[13px] text-muted">{app.categories.slice(0, 2).join(", ") || "App"}</span>
                </span>
                <Button size="sm" variant="secondary" disabled={connecting !== null} aria-label={`Connect ${app.name}`} onClick={() => connect(app)}>
                  {connecting === app.slug ? "Opening…" : "Connect"}
                </Button>
              </li>
            ))}
          </ul>
        )}
        {cursor ? (
          <Button className="mt-3" variant="secondary" disabled={more} onClick={loadMore}>
            {more ? "Loading…" : "Show more"}
          </Button>
        ) : null}
      </div>
    </div>
  );
}

function ConnectDialog({
  open,
  onOpenChange,
  configured,
  onCustom,
}: {
  open: boolean;
  onOpenChange: (open: boolean) => void;
  configured: boolean | null;
  onCustom: () => void;
}) {
  const [error, setError] = useState<string | null>(null);
  const onError = useCallback((m: string) => setError(m), []);
  return (
    <Dialog
      open={open}
      onOpenChange={(o) => {
        if (!o) setError(null);
        onOpenChange(o);
      }}
    >
      <DialogContent className="sm:max-w-2xl">
        <DialogHeader>
          <DialogTitle className="text-xl font-semibold">Connect an app</DialogTitle>
          <DialogDescription>Sign in once here. Each agent&apos;s Role says which apps it may use.</DialogDescription>
        </DialogHeader>
        {error ? (
          <p role="alert" className="text-[15px] text-danger">
            {error}
          </p>
        ) : null}
        {configured === false ? (
          <EmptyState icon={Blocks} title={NOT_SET_UP} body={NOT_SET_UP_HINT} />
        ) : configured ? (
          <Catalogue onError={onError} />
        ) : (
          <Skeleton className="h-40 rounded-card" />
        )}
        <p className="text-[13px] text-muted">
          Not in the list?{" "}
          <button type="button" className="font-medium text-primary underline-offset-2 hover:underline" onClick={onCustom}>
            Add a custom connection
          </button>{" "}
          for your own API or MCP server.
        </p>
      </DialogContent>
    </Dialog>
  );
}

function AttentionRow({ c, busy, onReconnect, onDisconnect }: { c: Connection; busy: boolean; onReconnect: () => void; onDisconnect: () => void }) {
  return (
    <li className="flex flex-wrap items-center gap-3 px-4 py-3">
      <span aria-hidden="true" className="flex size-9 shrink-0 items-center justify-center rounded-input bg-surface-muted text-warning">
        <Plug className="size-4" />
      </span>
      <span className="min-w-0 flex-1">
        <span className="block text-[15px] font-medium text-text">{attentionTitle(c)}</span>
        <span className="block text-[13px] text-muted">{attentionText(c)}</span>
      </span>
      {canReconnect(c) ? (
        <Button size="sm" disabled={busy} aria-label={`Reconnect ${c.label}`} onClick={onReconnect}>
          Reconnect
        </Button>
      ) : (
        <Button size="sm" variant="secondary" disabled={busy} aria-label={`Disconnect ${c.label}`} onClick={onDisconnect}>
          Disconnect
        </Button>
      )}
    </li>
  );
}

/** Reconnect lives only under Needs attention; a row here can only be disconnected. */
function AccountRow({ c, busy, onShare, onDisconnect }: { c: Connection; busy: boolean; onShare: () => void; onDisconnect: () => void }) {
  const chip = statusChip(c.status);
  return (
    <li className="flex flex-wrap items-center gap-x-3 gap-y-2 px-4 py-3">
      <Logo name={c.label} url={c.logo_url ?? null} />
      <span className="min-w-0 flex-1 basis-40">
        <span className="block truncate text-[15px] font-medium text-text">{c.label}</span>
        <span className="block truncate font-mono text-[13px] text-muted">
          {kindLabel(c.provider)} · {c.app}
        </span>
      </span>
      <span className="min-w-0 basis-full text-[13px] text-muted sm:basis-48">
        <UsedBy agents={c.used_by ?? []} />
      </span>
      <StatusChip status={chip.status} label={chip.label} />
      {c.status === "active" ? (
        <Button size="sm" variant="tertiary" disabled={busy} aria-label={`Share ${c.label}`} onClick={onShare}>
          Share
        </Button>
      ) : null}
      <Button size="sm" variant="tertiary" disabled={busy} aria-label={`Disconnect ${c.label}`} onClick={onDisconnect}>
        Disconnect
      </Button>
    </li>
  );
}

function Content() {
  const router = useRouter();
  const params = useSearchParams();
  const [seed, setSeed] = useState(() => parseFlash(params));
  const [notice, setNotice] = useState<{ tone: "success" | "error"; text: string } | null>(null);
  const [configured, setConfigured] = useState<boolean | null>(null);
  const [connections, setConnections] = useState<Connection[] | null>(null);
  const [failed, setFailed] = useState(false);
  const [attempt, setAttempt] = useState(0);
  const [error, setError] = useState<string | null>(null);
  const [busyId, setBusyId] = useState<string | null>(null);
  const [leaving, setLeaving] = useState<Connection | null>(null);
  const [connecting, setConnecting] = useState(false);
  const [adding, setAdding] = useState(false);
  const [logins, setLogins] = useState(false);
  const [sharing, setSharing] = useState<Connection | null>(null);
  const [shared, setShared] = useState<SharedConnection[]>([]);

  useEffect(() => {
    // Drop ?connected / ?failed from the address once it has been shown; back from a sign-in
    // started for an AI tool's request, go back to that request (it answers itself).
    if (!parseFlash(params)) return;
    const back = pendingConnectRequest();
    router.replace(back ? connectionRequestHref(back) : "/connections");
  }, [params, router]);

  useEffect(() => {
    // Website logins need the browser, which is off when its key isn't set.
    let live = true;
    browserEnabled().then(
      (on) => live && setLogins(on),
      () => undefined,
    );
    return () => {
      live = false;
    };
  }, []);

  useEffect(() => {
    let live = true;
    getSharedConnections().then(
      (r) => live && setShared(r),
      () => undefined,
    );
    return () => {
      live = false;
    };
  }, []);

  useEffect(() => {
    let live = true;
    listConnections().then(
      async (r) => {
        if (!live) return;
        setConfigured(r.configured);
        setConnections(r.connections);
        // A sign-in that finished in another tab is still "pending" here: ask the provider.
        for (const c of r.connections.filter((x) => x.status === "pending")) {
          refreshConnection(c.id).then(
            // The refresh answer has no used_by: keep the list's.
            (fresh) => live && setConnections((prev) => (prev ?? []).map((x) => (x.id === fresh.id ? { ...x, ...fresh } : x))),
            () => undefined,
          );
        }
      },
      () => live && setFailed(true),
    );
    return () => {
      live = false;
    };
  }, [attempt]);

  async function reconnect(c: Connection) {
    setBusyId(c.id);
    setError(null);
    try {
      const { redirect_url } = await connectApp(c.app);
      forgetConnect(); // not for an AI tool's request
      window.location.assign(redirect_url);
    } catch (e) {
      setError(errorMessage(e));
      setBusyId(null);
    }
  }

  const requestId = requestParam(params);
  const flash = notice ?? (seed ? flashText(seed, connections ?? []) : null);
  const attention = (connections ?? []).filter(needsAttention);
  const accounts = (connections ?? []).filter((c) => !needsAttention(c));

  return (
    <div className="mx-auto w-full max-w-[1100px] pt-6 pb-16 md:pt-8">
      <PageHeader
        title="Connections"
        description={`The app accounts${logins ? " and website logins" : ""} your agents use. Connect them once here; each agent's Role says which ones it may use.`}
        actions={
          <Button onClick={() => setConnecting(true)}>
            <Plus aria-hidden="true" /> Connect an app
          </Button>
        }
      />

      {flash ? (
        <div
          role="status"
          className={`mt-6 flex items-start gap-2 rounded-card border px-4 py-3 text-[15px] text-text ${flash.tone === "success" ? "border-success" : "border-danger"}`}
        >
          {flash.tone === "success" ? (
            <CheckCircle2 aria-hidden="true" className="mt-0.5 size-4 shrink-0 text-success" />
          ) : (
            <TriangleAlert aria-hidden="true" className="mt-0.5 size-4 shrink-0 text-danger" />
          )}
          <span className="flex-1">{flash.text}</span>
          <button
            type="button"
            aria-label="Dismiss"
            className="text-muted hover:text-text"
            onClick={() => {
              setSeed(null);
              setNotice(null);
            }}
          >
            <X className="size-4" aria-hidden="true" />
          </button>
        </div>
      ) : null}
      {error ? (
        <p role="alert" className="mt-4 text-[15px] text-danger">
          {error}
        </p>
      ) : null}

      {requestId ? (
        <ConnectionRequest
          key={requestId}
          requestId={requestId}
          connections={connections ?? []}
          onConnected={(c) => setConnections((prev) => [{ ...c, used_by: [] }, ...(prev ?? []).filter((x) => x.id !== c.id)])}
        />
      ) : null}

      {failed ? (
        <div className="mt-6">
          <EmptyState
            icon={CloudOff}
            title="Can't load your connections"
            body="Check your connection and try again."
            action={
              <Button
                onClick={() => {
                  setFailed(false);
                  setAttempt((n) => n + 1);
                }}
              >
                Retry
              </Button>
            }
          />
        </div>
      ) : (
        <>
          {attention.length > 0 ? (
            <Section id="attention-h" title="Needs attention">
              <div className="overflow-hidden rounded-card border border-warning bg-surface">
                <ul aria-labelledby="attention-h" className="divide-y divide-border">
                  {attention.map((c) => (
                    <AttentionRow key={c.id} c={c} busy={busyId === c.id} onReconnect={() => reconnect(c)} onDisconnect={() => setLeaving(c)} />
                  ))}
                </ul>
              </div>
            </Section>
          ) : null}

          <Section id="accounts-h" title="App accounts" note={accounts.length > 0 ? accountsNote(accounts) : undefined}>
            {!connections ? (
              <Skeleton className="h-20 rounded-card" />
            ) : accounts.length === 0 ? (
              <div className="rounded-card border border-border bg-surface px-4 py-3 text-[15px] text-muted">
                {attention.length > 0 ? "No other accounts connected." : "Nothing connected yet. Connect an app to let your agents use it."}
              </div>
            ) : (
              <div className="overflow-hidden rounded-card border border-border bg-surface">
                <ul aria-labelledby="accounts-h" className="divide-y divide-border">
                  {accounts.map((c) => (
                    <AccountRow key={c.id} c={c} busy={busyId === c.id} onShare={() => setSharing(c)} onDisconnect={() => setLeaving(c)} />
                  ))}
                </ul>
              </div>
            )}
          </Section>

          <SharedConnections rows={shared} />

          {logins ? <Logins /> : null}
        </>
      )}

      <ConnectDialog
        open={connecting}
        onOpenChange={setConnecting}
        configured={configured}
        onCustom={() => {
          setConnecting(false);
          setAdding(true);
        }}
      />
      <CustomDialog
        open={adding}
        onOpenChange={setAdding}
        onAdded={(c) => {
          setConnections((prev) => [{ ...c, used_by: [] }, ...(prev ?? [])]);
          setNotice({ tone: "success", text: `${c.label} is connected.` });
        }}
      />
      {sharing ? (
        <ConnectionShareDialog id={sharing.id} label={sharing.label} open onOpenChange={(o) => !o && setSharing(null)} />
      ) : null}
      <ConfirmDialog
        open={leaving !== null}
        onOpenChange={(o) => !o && setLeaving(null)}
        title={leaving ? `Disconnect ${leaving.label}?` : "Disconnect?"}
        description={leaving ? disconnectText(leaving) : ""}
        confirmLabel="Disconnect"
        destructive
        onConfirm={async () => {
          if (!leaving) return;
          try {
            await disconnectConnection(leaving.id);
            setConnections((prev) => (prev ?? []).filter((x) => x.id !== leaving.id));
          } catch (e) {
            setError(errorMessage(e));
          }
        }}
      />
    </div>
  );
}

export function ConnectionsPage() {
  return <Content />;
}
