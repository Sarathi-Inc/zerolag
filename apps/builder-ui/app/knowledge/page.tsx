"use client";

// Knowledge (#219): the documents agents search. Everyone sees the sources they may read;
// owners and admins add sources, upload documents, choose who reads them, and delete them.
// An upload is scanned, parsed and indexed in the background: its status updates here.

import { useCallback, useEffect, useState } from "react";
import { mediaType, processing, versionText, type Source } from "@/lib/memory";
import { Header } from "../header";
import { Session, useSession } from "../session";

export default function Knowledge() {
  return (
    <Session>
      <Header />
      <main className="page">
        <Sources />
      </main>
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

  async function act(step: () => Promise<unknown>) {
    setProblem(null);
    try {
      await step();
      await load();
    } catch (err) {
      setProblem(message(err));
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
    <section>
      <h1>Knowledge</h1>
      <p className="muted">
        Documents agents can search, for the people allowed to read them. A spec names a source by
        its key or ID.
      </p>
      {problem && <p role="alert">{problem}</p>}
      {sources === null ? (
        <p aria-busy="true">Loading…</p>
      ) : sources.length === 0 ? (
        <p>No sources yet.</p>
      ) : (
        sources.map((s) => (
          <div key={s.id}>
            <h2>
              {s.name} <span className="muted small">{s.key ?? s.id}</span>
            </h2>
            <p className="small">
              Read by: {s.everyone ? "everyone in the tenant" : s.readers.join(", ")}
              {admin && (
                <>
                  {" "}
                  <button
                    className="small"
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
                  </button>{" "}
                  <button className="small" onClick={() => act(() => api.del(path(s)))}>
                    Delete source
                  </button>
                </>
              )}
            </p>
            <ul>
              {(s.versions ?? []).length === 0 && <li className="muted">No documents yet.</li>}
              {(s.versions ?? []).map((v) => (
                <li key={v.version}>
                  v{v.version} {v.filename ?? "(unnamed)"} ·{" "}
                  <span className={`badge ${v.status === "ready" ? "ok" : v.status === "failed" ? "bad" : "info"}`}>
                    {versionText(v)}
                  </span>
                  {s.active_version === v.version && <span className="muted small"> · in use</span>}
                </li>
              ))}
            </ul>
            {admin && (
              <label className="small">
                Upload a document (PDF, Word, text, Markdown, HTML, CSV):{" "}
                <input
                  type="file"
                  accept=".pdf,.doc,.docx,.odt,.rtf,.txt,.md,.html,.csv"
                  onChange={(e) => {
                    const file = e.target.files?.[0];
                    e.target.value = "";
                    if (file)
                      act(() =>
                        api.upload(
                          `${path(s)}/documents?filename=${encodeURIComponent(file.name)}`,
                          file,
                          mediaType(file),
                        ),
                      );
                  }}
                />
              </label>
            )}
          </div>
        ))
      )}
      {admin && (
        <form onSubmit={create}>
          <h2>New source</h2>
          <label>
            Name <input value={name} onChange={(e) => setName(e.target.value)} required />
          </label>{" "}
          <label>
            Key{" "}
            <input
              value={key}
              placeholder="e.g. policies"
              pattern="[a-z][a-z0-9_\-]{0,62}"
              onChange={(e) => setKey(e.target.value)}
            />
          </label>{" "}
          <label>
            <input type="checkbox" checked={everyone} onChange={(e) => setEveryone(e.target.checked)} />{" "}
            Everyone in the tenant may read it
          </label>
          <p>
            <button className="primary" type="submit">
              Create
            </button>
          </p>
        </form>
      )}
    </section>
  );
}
