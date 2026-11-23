"use client";

// The home page: who you are, and your tenant's agents. Building (#168) and runs and
// approvals (#169) start from here.

import { useEffect, useState } from "react";
import type { AgentSummary } from "@/lib/api";
import { Session, useSession } from "./session";

export default function Home() {
  return (
    <Session>
      <Header />
      <main className="page">
        <Agents />
      </main>
    </Session>
  );
}

function Header() {
  const { user, me, signOut } = useSession();
  const name = user.profile.name ?? user.profile.preferred_username ?? me.principal_id;
  return (
    <header className="bar">
      <strong>Agent Builder</strong>
      <span className="who">
        {name} · <span title="Your roles in this tenant">{me.roles.join(", ") || "no roles"}</span>
      </span>
      <button onClick={() => signOut()}>Sign out</button>
    </header>
  );
}

function Agents() {
  const { api } = useSession();
  const [agents, setAgents] = useState<AgentSummary[] | null>(null);
  const [problem, setProblem] = useState<string | null>(null);

  useEffect(() => {
    api
      .get<{ agents: AgentSummary[] }>("/v1/agents")
      .then((r) => setAgents(r.agents))
      .catch((err) => setProblem(err instanceof Error ? err.message : String(err)));
  }, [api]);

  if (problem) return <p role="alert">Couldn&apos;t load your agents: {problem}</p>;
  if (!agents) return <p aria-busy="true">Loading your agents…</p>;
  return (
    <section>
      <h1>Agents</h1>
      {agents.length === 0 ? (
        <p>No agents yet.</p>
      ) : (
        <table>
          <thead>
            <tr>
              <th>Agent</th>
              <th>Version</th>
              <th>Published</th>
            </tr>
          </thead>
          <tbody>
            {agents.map((a) => (
              <tr key={a.agent_id}>
                <td>{a.agent_id}</td>
                <td>{a.version}</td>
                <td>{a.published_at ? new Date(a.published_at).toLocaleString() : "—"}</td>
              </tr>
            ))}
          </tbody>
        </table>
      )}
    </section>
  );
}
