"use client";

import { useCallback, useEffect, useState } from "react";
import { KeyRound, Plus } from "lucide-react";
import { errorMessage } from "@/lib/api";
import {
  EMPTY_LOGINS,
  LOGINS_NOTE,
  LOGIN_HELP,
  createProfile,
  deleteProfile,
  listProfiles,
  loginNote,
  normalizeStartUrl,
  startLoginSession,
  stopRun,
  type BrowserProfile,
  type BrowserRunDetail,
} from "@/lib/browser";
import { Button } from "@/components/ui/button";
import { Input } from "@/components/ui/input";
import { Skeleton } from "@/components/ui/skeleton";
import { ConfirmDialog } from "@/components/studio/confirm-dialog";
import { LiveFrame } from "@/components/studio/browser/run-detail";

function AddLogin({ onSaved, onCancel }: { onSaved: () => void; onCancel: () => void }) {
  const [name, setName] = useState("");
  const [url, setUrl] = useState("");
  const [session, setSession] = useState<BrowserRunDetail | null>(null);
  const [busy, setBusy] = useState(false);
  const [error, setError] = useState<string | null>(null);

  async function start() {
    const start_url = normalizeStartUrl(url);
    if (!name.trim() || !start_url) return setError("Give the login a name and the page to log in on.");
    setBusy(true);
    setError(null);
    try {
      const profile = await createProfile(name.trim());
      setSession(await startLoginSession(profile.id, start_url));
    } catch (e) {
      setError(errorMessage(e));
    } finally {
      setBusy(false);
    }
  }

  async function save() {
    if (!session) return;
    setBusy(true);
    try {
      await stopRun(session.id); // closing the session keeps what you logged in to
      onSaved();
    } catch (e) {
      setError(errorMessage(e));
    } finally {
      setBusy(false);
    }
  }

  return (
    <div className="flex flex-col gap-3 rounded-card border border-border bg-surface p-4">
      {session?.live_view_url ? (
        <>
          <p className="text-[13px] text-muted">{LOGIN_HELP}</p>
          <LiveFrame url={session.live_view_url} />
          <div className="flex gap-2">
            <Button onClick={() => void save()} disabled={busy}>
              Save login
            </Button>
          </div>
        </>
      ) : (
        <>
          <label className="flex flex-col gap-1 text-[13px] text-muted">
            Name
            <Input value={name} onChange={(e) => setName(e.target.value)} maxLength={100} placeholder="Work portal" />
          </label>
          <label className="flex flex-col gap-1 text-[13px] text-muted">
            Page to log in on
            <Input value={url} onChange={(e) => setUrl(e.target.value)} placeholder="example.com/login" inputMode="url" />
          </label>
          <div className="flex gap-2">
            <Button onClick={() => void start()} disabled={busy}>
              Start
            </Button>
            <Button variant="secondary" onClick={onCancel} disabled={busy}>
              Cancel
            </Button>
          </div>
        </>
      )}
      {error ? (
        <p role="alert" className="text-[13px] text-danger">
          {error}
        </p>
      ) : null}
    </div>
  );
}

export function Logins() {
  const [profiles, setProfiles] = useState<BrowserProfile[] | null>(null);
  const [error, setError] = useState<string | null>(null);
  const [adding, setAdding] = useState(false);
  const [removing, setRemoving] = useState<BrowserProfile | null>(null);

  const load = useCallback(async () => {
    try {
      setProfiles(await listProfiles());
      setError(null);
    } catch (e) {
      setProfiles([]);
      setError(errorMessage(e));
    }
  }, []);
  useEffect(() => {
    let live = true;
    listProfiles().then(
      (p) => live && setProfiles(p),
      (e) => {
        if (!live) return;
        setProfiles([]);
        setError(errorMessage(e));
      },
    );
    return () => {
      live = false;
    };
  }, []);

  return (
    <section aria-labelledby="logins-h" className="mt-8">
      <div className="mb-3.5 flex flex-wrap items-baseline justify-between gap-2">
        <h2 id="logins-h" className="text-[17px] font-bold tracking-tight text-text">
          Website logins
        </h2>
        <span className="text-[13px] text-ink-3">{LOGINS_NOTE}</span>
      </div>
      {adding ? (
        <div className="mb-3">
          <AddLogin
            onCancel={() => {
              setAdding(false);
              void load();
            }}
            onSaved={() => {
              setAdding(false);
              void load();
            }}
          />
        </div>
      ) : null}
      {error ? (
        <p role="alert" className="mb-3 text-[13px] text-danger">
          {error}
        </p>
      ) : null}
      {!profiles ? (
        <Skeleton className="h-16 rounded-card" />
      ) : (
        <div className="overflow-hidden rounded-card border border-border bg-surface">
          {profiles.length > 0 ? (
            <ul aria-labelledby="logins-h" className="divide-y divide-border">
              {profiles.map((p) => (
                <li key={p.id} className="flex flex-wrap items-center gap-3 px-4 py-3">
                  <span
                    aria-hidden="true"
                    className="flex size-9 shrink-0 items-center justify-center rounded-input bg-primary-soft text-primary"
                  >
                    <KeyRound className="size-4" />
                  </span>
                  <span className="min-w-0 flex-1">
                    <span className="block truncate text-[15px] font-medium text-text">{p.name}</span>
                    <span className="block text-[13px] text-muted">{loginNote(p)}</span>
                  </span>
                  <Button size="sm" variant="tertiary" aria-label={`Delete ${p.name}`} onClick={() => setRemoving(p)}>
                    Delete
                  </Button>
                </li>
              ))}
            </ul>
          ) : !adding ? (
            <p className="px-4 py-3 text-[15px] text-muted">{EMPTY_LOGINS}</p>
          ) : null}
          {!adding ? (
            <div className="border-t border-border px-4 py-3 first:border-t-0">
              <Button size="sm" variant="secondary" onClick={() => setAdding(true)}>
                <Plus aria-hidden="true" /> Add a website login
              </Button>
            </div>
          ) : null}
        </div>
      )}
      <ConfirmDialog
        open={!!removing}
        onOpenChange={(o) => !o && setRemoving(null)}
        title={removing ? `Delete ${removing.name}?` : "Delete this login?"}
        description="Agents will no longer be able to use it. You can add it again later."
        confirmLabel="Delete"
        destructive
        onConfirm={async () => {
          if (!removing) return;
          try {
            await deleteProfile(removing.id);
            setRemoving(null);
            await load();
          } catch (e) {
            setError(errorMessage(e));
            setRemoving(null);
          }
        }}
      />
    </section>
  );
}
