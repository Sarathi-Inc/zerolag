"use client";

// Knowledge (#219): the documents agents search. Everyone sees the sources they may read;
// owners and admins add sources, upload documents, choose who reads them, and delete them.
// An upload is scanned, parsed and indexed in the background: its status updates here.

import { useCallback, useEffect, useState } from "react";
import { mediaType, processing, versionText, type Source } from "@/lib/memory";
import { FileText } from "lucide-react";
import { AppShell } from "@/components/AppShell";
import { Button } from "@/components/Button";
import { ConfirmDialog } from "@/components/ConfirmDialog";
import { EmptyState } from "@/components/EmptyState";
import { Field } from "@/components/Field";
import { List, Row } from "@/components/List";
import { PageHeader } from "@/components/PageHeader";
import { Panel } from "@/components/Panel";
import { Skeleton } from "@/components/Skeleton";
import { Status } from "@/components/Status";
import { useToast } from "@/components/Toast";
import { Session, useSession } from "../session";

export default function Knowledge() {
  return (
    <Session>
      <AppShell>
        <Sources />
      </AppShell>
    </Session>
  );
}

function message(err: unknown): string {
  return err instanceof Error ? err.message : String(err);
}

function Sources() {
  const { api, me } = useSession();
  const admin = me.roles.includes("owner") || me.roles.includes("admin");
  const [sources, setSources] = useState<Source[] | null>(null);
  const [problem, setProblem] = useState<string | null>(null);
  const [name, setName] = useState("");
  const [key, setKey] = useState("");
  const [everyone, setEveryone] = useState(true);
  const [deleting, setDeleting] = useState<Source | null>(null);
  const [deleteBusy, setDeleteBusy] = useState(false);
  const toast = useToast();

  const load = useCallback(async () => {
    try {
      const list = (await api.get<{ sources: Source[] }>("/v1/knowledge/sources")).sources;
      // With each source's documents, to show how their ingestion went.
      setSources(
        await Promise.all(
          list.map((s) => api.get<Source>(`/v1/knowledge/sources/${encodeURIComponent(s.id)}`)),
        ),
      );
    } catch (err) {
      setProblem(message(err));
    }
  }, [api]);

  useEffect(() => {
    load();
  }, [load]);

  // While a document is being processed, look again every few seconds.
  const busy = (sources ?? []).some((s) => (s.versions ?? []).some(processing));
  useEffect(() => {
    if (!busy) return;
    const timer = setInterval(load, 3000);
    return () => clearInterval(timer);
  }, [busy, load]);

  async function act(step: () => Promise<unknown>): Promise<boolean> {
    setProblem(null);
    try {
      await step();
      await load();
      return true;
    } catch (err) {
      setProblem(message(err));
      return false;
    }
  }

  async function create(e: React.FormEvent) {
    e.preventDefault();
    await act(() =>
      api.post("/v1/knowledge/sources", {
        name,
        key: key || null,
        everyone,
        readers: everyone ? [] : [me.principal_id],
      }),
    );
    setName("");
    setKey("");
  }

  const path = (s: Source) => `/v1/knowledge/sources/${encodeURIComponent(s.id)}`;
  return (
    <>
      <PageHeader
        title="Knowledge"
        description="Documents agents can search, for the people allowed to read them. A spec names a source by its key or ID."
      />
      {problem && (
        <p role="alert" className="alert">
          {problem}
        </p>
      )}
      {sources === null ? (
        <Skeleton label="Loading knowledge sources" rows={2} />
      ) : sources.length === 0 ? (
        <EmptyState
          title={admin ? "No sources yet. Create one below, then upload documents to it." : "No sources yet. An owner or admin can create one."}
        />
      ) : (
        sources.map((s) => (
          <Panel
            key={s.id}
            title={
              <>
                {s.name} <span className="mono-id muted">{s.key ?? s.id}</span>
              </>
            }
            description={`Read by: ${s.everyone ? "everyone in the tenant" : s.readers.join(", ")}`}
            labelledBy={`source-${s.id}`}
            actions={
              admin && (
                <>
                  <Button
                    size="sm"
                    onClick={() =>
                      act(() =>
                        api.put(`${path(s)}/access`, {
                          everyone: !s.everyone,
                          readers: s.everyone ? [me.principal_id] : [],
                        }),
                      )
                    }
                  >
                    {s.everyone ? "Make it only mine" : "Share with everyone"}
                  </Button>
                  <Button size="sm" variant="quiet" onClick={() => setDeleting(s)}>
                    Delete source
                  </Button>
                </>
              )
            }
          >
            {(s.versions ?? []).length === 0 ? (
              <p className="muted">No documents yet.</p>
            ) : (
              <List label={`Documents in ${s.name}`} className="list-joined">
                {(s.versions ?? []).map((v) => (
                  <Row
                    key={v.version}
                    mark={<span className="row-icon"><FileText size={18} aria-hidden="true" /></span>}
                    title={v.filename ?? "(unnamed)"}
                    detail={`v${v.version}${s.active_version === v.version ? ", in use" : ""}`}
                    trailing={
                      <Status tone={v.status === "ready" ? "ok" : v.status === "failed" ? "danger" : "wait"}>
                        {versionText(v)}
                      </Status>
                    }
                  />
                ))}
              </List>
            )}
            {admin && (
              <div className="field upload">
                <label htmlFor={`upload-${s.id}`}>Upload a document</label>
                <input
                  id={`upload-${s.id}`}
                  type="file"
                  accept=".pdf,.doc,.docx,.odt,.rtf,.txt,.md,.html,.csv"
                  aria-describedby={`upload-${s.id}-hint`}
                  onChange={(e) => {
                    const file = e.target.files?.[0];
                    e.target.value = "";
                    if (file)
                      void act(() =>
                        api.upload(
                          `${path(s)}/documents?filename=${encodeURIComponent(file.name)}`,
                          file,
                          mediaType(file),
                        ),
                      );
                  }}
                />
                <p id={`upload-${s.id}-hint`} className="field-hint">
                  PDF, Word, text, Markdown, HTML or CSV.
                </p>
              </div>
            )}
          </Panel>
        ))
      )}
      <ConfirmDialog
        open={deleting !== null}
        title={`Delete ${deleting?.name ?? ""}?`}
        body={<p>Its documents and their search index are deleted, and agents that search it find nothing there.</p>}
        confirmLabel="Delete"
        busy={deleteBusy}
        onConfirm={async () => {
          if (!deleting) return;
          setDeleteBusy(true);
          const ok = await act(() => api.del(path(deleting)));
          setDeleteBusy(false);
          setDeleting(null);
          if (ok) toast("Deleted");
        }}
        onCancel={() => setDeleting(null)}
      />
      {admin && (
        <Panel title="New source" labelledBy="new-source">
          <form onSubmit={create}>
            <div className="form-grid">
              <Field label="Name">
                <input value={name} onChange={(e) => setName(e.target.value)} required />
              </Field>
              <Field label="Key" hint="Lowercase letters, digits, - and _. Specs name the source by it.">
                <input
                  value={key}
                  placeholder="e.g. policies"
                  pattern="[a-z][a-z0-9_\-]{0,62}"
                  onChange={(e) => setKey(e.target.value)}
                />
              </Field>
            </div>
            <label className="check">
              <input type="checkbox" checked={everyone} onChange={(e) => setEveryone(e.target.checked)} />
              Everyone in the tenant may read it
            </label>
            <Button variant="primary" type="submit">
              Create
            </Button>
          </form>
        </Panel>
      )}
    </>
  );
}
