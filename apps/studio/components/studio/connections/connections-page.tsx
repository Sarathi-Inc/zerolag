"use client";

import { useCallback, useEffect, useRef, useState } from "react";
import { useRouter, useSearchParams } from "next/navigation";
import { Blocks, CheckCircle2, CloudOff, Plus, Search, TriangleAlert, X } from "lucide-react";
import { errorMessage } from "@/lib/api";
import {
  NOT_SET_UP,
  NOT_SET_UP_HINT,
  canReconnect,
  connectApp,
  disconnectConnection,
  flashText,
  parseFlash,
  kindLabel,
  listConnections,
  refreshConnection,
  searchCatalog,
  statusChip,
  type CatalogApp,
  type Connection,
} from "@/lib/connections";
import { PageHeader } from "@/components/studio/page-header";
import { EmptyState } from "@/components/studio/empty-state";
import { ConfirmDialog } from "@/components/studio/confirm-dialog";
import { StatusChip } from "@/components/studio/status-chip";
import { Button } from "@/components/ui/button";
import { Input } from "@/components/ui/input";
import { Skeleton } from "@/components/ui/skeleton";
import { CustomDialog } from "./custom-dialog";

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
      window.location.assign(redirect_url);
    } catch (e) {
      onError(errorMessage(e));
      setConnecting(null);
    }
  }

  return (
    <section aria-labelledby="catalogue-h" className="mt-8">
      <h2 id="catalogue-h" className="text-xl font-semibold text-text">
        Connect an app
      </h2>
      <div className="relative mt-3 max-w-md">
        <Search aria-hidden="true" className="pointer-events-none absolute top-1/2 left-3 size-4 -translate-y-1/2 text-muted" />
        <Input aria-label="Search apps" type="search" placeholder="Search apps, like Gmail or Slack" className="pl-9" value={query} onChange={(e) => setQuery(e.target.value)} />
      </div>
      <div className="mt-4" aria-live="polite">
        {!apps ? (
          <Skeleton className="h-40 rounded-card" />
        ) : apps.length === 0 ? (
          <p className="text-[15px] text-muted">{query ? `No apps match “${query}”.` : "No apps to show right now."}</p>
        ) : (
          <ul aria-label="Apps" className="grid grid-cols-[minmax(0,1fr)] gap-2 sm:grid-cols-2 lg:grid-cols-3">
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
    </section>
  );
}

function ConnectionRow({
  c,
  busy,
  onReconnect,
  onDisconnect,
}: {
  c: Connection;
  busy: boolean;
  onReconnect: () => void;
  onDisconnect: () => void;
}) {
  const chip = statusChip(c.status);
  return (
    <li className="flex flex-wrap items-center gap-3 rounded-card border border-border bg-surface p-3">
      <Logo name={c.label} url={null} />
      <span className="min-w-0 flex-1">
        <span className="block truncate text-[15px] font-medium text-text">{c.label}</span>
        <span className="block text-[13px] text-muted">{kindLabel(c.provider)}</span>
      </span>
      <StatusChip status={chip.status} label={chip.label} />
      {canReconnect(c) ? (
        <Button size="sm" variant="secondary" disabled={busy} aria-label={`Reconnect ${c.label}`} onClick={onReconnect}>
          Reconnect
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
  const [adding, setAdding] = useState(false);
  const onError = useCallback((m: string) => setError(m), []);

  useEffect(() => {
    // Drop ?connected / ?failed from the address once it has been shown.
    if (parseFlash(params)) router.replace("/connections");
  }, [params, router]);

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
            (fresh) => live && setConnections((prev) => (prev ?? []).map((x) => (x.id === fresh.id ? fresh : x))),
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
      window.location.assign(redirect_url);
    } catch (e) {
      setError(errorMessage(e));
      setBusyId(null);
    }
  }

  const addButton = (
    <Button variant="secondary" onClick={() => setAdding(true)}>
      <Plus aria-hidden="true" /> Add a custom connection
    </Button>
  );

  const flash = notice ?? (seed ? flashText(seed, connections ?? []) : null);

  return (
    <div className="mx-auto w-full max-w-[1100px] pt-6 md:pt-8">
      <PageHeader title="Connections" description="Apps and services your agents can use, like Gmail, Slack or your own API." actions={addButton} />

      {flash ? (
        <div
          role="status"
          className={`mt-4 flex items-start gap-2 rounded-card border px-4 py-3 text-[15px] text-text ${flash.tone === "success" ? "border-success" : "border-danger"}`}
        >
          {flash.tone === "success" ? (
            <CheckCircle2 aria-hidden="true" className="mt-0.5 size-4 shrink-0 text-success" />
          ) : (
            <TriangleAlert aria-hidden="true" className="mt-0.5 size-4 shrink-0 text-danger" />
          )}
          <span className="flex-1">{flash.text}</span>
          <button type="button" aria-label="Dismiss" className="text-muted hover:text-text" onClick={() => {
            setSeed(null);
            setNotice(null);
          }}>
            <X className="size-4" aria-hidden="true" />
          </button>
        </div>
      ) : null}
      {error ? (
        <p role="alert" className="mt-4 text-[15px] text-danger">
          {error}
        </p>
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
          <section aria-labelledby="yours-h" className="mt-8">
            <h2 id="yours-h" className="text-xl font-semibold text-text">
              Your connections
            </h2>
            <div className="mt-3">
              {!connections ? (
                <Skeleton className="h-20 rounded-card" />
              ) : connections.length === 0 ? (
                <p className="text-[15px] text-muted">Nothing connected yet.</p>
              ) : (
                <ul aria-label="Your connections" className="flex flex-col gap-2">
                  {connections.map((c) => (
                    <ConnectionRow key={c.id} c={c} busy={busyId === c.id} onReconnect={() => reconnect(c)} onDisconnect={() => setLeaving(c)} />
                  ))}
                </ul>
              )}
            </div>
          </section>

          {configured === false ? (
            <div className="mt-8">
              <EmptyState icon={Blocks} title={NOT_SET_UP} body={NOT_SET_UP_HINT} />
            </div>
          ) : configured ? (
            <Catalogue onError={onError} />
          ) : null}
        </>
      )}

      <CustomDialog
        open={adding}
        onOpenChange={setAdding}
        onAdded={(c) => {
          setConnections((prev) => [c, ...(prev ?? [])]);
          setNotice({ tone: "success", text: `${c.label} is connected.` });
        }}
      />
      <ConfirmDialog
        open={leaving !== null}
        onOpenChange={(o) => !o && setLeaving(null)}
        title={leaving ? `Disconnect ${leaving.label}?` : "Disconnect?"}
        description="Agents will stop being able to use it. You can connect it again later."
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
