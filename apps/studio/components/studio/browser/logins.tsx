"use client";

import { useCallback, useEffect, useState } from "react";
import { Plus, Trash2 } from "lucide-react";
import { errorMessage } from "@/lib/api";
import {
  EMPTY_LOGINS,
  LOGIN_HELP,
  createProfile,
  deleteProfile,
  listProfiles,
  normalizeStartUrl,
  startLoginSession,
  stopRun,
  type BrowserProfile,
  type BrowserRunDetail,
} from "@/lib/browser";
import { Button } from "@/components/ui/button";
import { Input } from "@/components/ui/input";
import { ConfirmDialog } from "@/components/studio/confirm-dialog";
import { LiveFrame } from "./run-detail";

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
    <section aria-label="Saved logins" className="flex flex-col gap-3">
      <div className="flex items-center justify-between gap-2">
        <h2 className="text-xl font-semibold text-text">Saved logins</h2>
        {!adding ? (
          <Button variant="secondary" onClick={() => setAdding(true)}>
            <Plus aria-hidden="true" /> Add login
          </Button>
        ) : null}
      </div>
      {adding ? (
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
      ) : null}
      {error ? (
        <p role="alert" className="text-[13px] text-danger">
          {error}
        </p>
      ) : null}
      {profiles && profiles.length === 0 && !adding ? <p className="text-[13px] text-muted">{EMPTY_LOGINS}</p> : null}
      <ul className="flex flex-col gap-2">
        {(profiles ?? []).map((p) => (
          <li key={p.id} className="flex items-center justify-between gap-3 rounded-card border border-border bg-surface px-4 py-3">
            <span className="min-w-0 truncate text-[15px] font-medium text-text">{p.name}</span>
            <Button variant="tertiary" size="icon" aria-label={`Delete ${p.name}`} onClick={() => setRemoving(p)}>
              <Trash2 aria-hidden="true" />
            </Button>
          </li>
        ))}
      </ul>
      <ConfirmDialog
        open={!!removing}
        onOpenChange={(o) => !o && setRemoving(null)}
        title="Delete this login?"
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
