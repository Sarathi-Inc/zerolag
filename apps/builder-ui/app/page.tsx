"use client";

// The home page: who you are, and your tenant's agents. Building (#168) and runs and
// approvals (#169) start from here.

import { useEffect, useState } from "react";
import type { AgentSummary } from "@/lib/api";
import { Header } from "./header";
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
      <div className="row">
        <h1>Agents</h1>
        <a className="button primary" href="/builder">
          Build an agent
        </a>
      </div>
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
                <td>
                  <a href={`/agents/${encodeURIComponent(a.agent_id)}`}>{a.agent_id}</a>
                </td>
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
