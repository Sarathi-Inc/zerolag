"use client";

// Your builder sessions, and a new one (ADR 0013 §7, #168).

import { useEffect, useState } from "react";
import type { SessionSummary } from "@/lib/api";
import { canBuild } from "../header";
import { AppShell } from "@/components/AppShell";
import { Session, useSession } from "../session";

export default function Builder() {
  return (
    <Session>
      <AppShell>
        <Sessions />
      </AppShell>
    </Session>
  );
}

function Sessions() {
  const { api, me } = useSession();
  const [sessions, setSessions] = useState<SessionSummary[] | null>(null);
  const [problem, setProblem] = useState<string | null>(null);
  const [starting, setStarting] = useState(false);

  useEffect(() => {
    if (!canBuild(me.roles)) return;
    api
      .get<{ sessions: SessionSummary[] }>("/v1/builder/sessions")
      .then((r) => setSessions(r.sessions))
      .catch((err) => setProblem(err instanceof Error ? err.message : String(err)));
  }, [api, me.roles]);

  if (!canBuild(me.roles)) {
    return (
      <section>
        <h1>Build an agent</h1>
        <p>Building agents needs the owner or publisher role. Ask an owner of your tenant.</p>
      </section>
    );
  }

  async function start() {
    setStarting(true);
    try {
      const made = await api.post<{ id: string }>("/v1/builder/sessions");
      window.location.assign(`/builder/${encodeURIComponent(made.id)}`);
    } catch (err) {
      setProblem(err instanceof Error ? err.message : String(err));
      setStarting(false);
    }
  }

  return (
    <section>
      <div className="row">
        <h1>Build an agent</h1>
        <button className="primary" onClick={start} disabled={starting}>
          {starting ? "Starting…" : "New agent"}
        </button>
      </div>
      <p className="muted">
        Describe what the agent should do. The builder asks what it needs to know, drafts the
        agent and its tests, and shows you everything it would be allowed to do before you publish.
      </p>
      {problem && <p role="alert">{problem}</p>}
      {!sessions ? (
        <p aria-busy="true">Loading your sessions…</p>
      ) : sessions.length === 0 ? (
        <p>No sessions yet.</p>
      ) : (
        <table>
          <thead>
            <tr>
              <th>Agent</th>
              <th>Status</th>
              <th>Turns</th>
              <th>Cost</th>
              <th>Updated</th>
            </tr>
          </thead>
          <tbody>
            {sessions.map((s) => (
              <tr key={s.id}>
                <td>
                  <a href={`/builder/${encodeURIComponent(s.id)}`}>{s.title ?? "Untitled"}</a>
                </td>
                <td>{s.published ? `published ${s.published}` : s.status}</td>
                <td>{s.turns}</td>
                <td>{Number(s.cost_credits).toFixed(2)}</td>
                <td>{new Date(s.updated_at).toLocaleString()}</td>
              </tr>
            ))}
          </tbody>
        </table>
      )}
    </section>
  );
}
