"use client";

// One agent (#170): what it does, what it may do, and running it. A run goes through the
// usual admission (POST /v1/agents/{id}/runs), then its page follows it.

import { useParams } from "next/navigation";
import { useEffect, useState } from "react";
import { ApiError } from "@/lib/api";
import { sampleInput } from "@/lib/sample";
import { Header } from "../../header";
import { Session, useSession } from "../../session";

export default function Agent() {
  return (
    <Session>
      <Header />
      <main className="page">
        <AgentDetails />
      </main>
    </Session>
  );
}

interface AgentView {
  agent_id: string;
  version: string;
  published_at: string | null;
  spec: {
    metadata?: { name?: string; description?: string };
    contract?: { input?: { properties?: Record<string, unknown> } };
    permissions?: { connector_actions?: string[]; side_effects?: boolean };
    approvals?: { connector_action: string; approver_roles: string[] }[];
    workflow?: { nodes?: { id: string; type: string; approver_roles?: string[] }[] };
  };
}

function AgentDetails() {
  const { id } = useParams<{ id: string }>();
  const { api } = useSession();
  const [agent, setAgent] = useState<AgentView | null>(null);
  const [input, setInput] = useState("");
  const [problem, setProblem] = useState<string | null>(null);
  const [starting, setStarting] = useState(false);

  useEffect(() => {
    api
      .get<AgentView>(`/v1/agents/${encodeURIComponent(id)}`)
      .then((a) => {
        setAgent(a);
        setInput(JSON.stringify(sampleInput(a.spec.contract?.input as never), null, 2));
      })
      .catch((err) => setProblem(err instanceof Error ? err.message : String(err)));
  }, [api, id]);

  async function run() {
    setProblem(null);
    let parsed: unknown;
    try {
      parsed = JSON.parse(input);
    } catch {
      setProblem("The input isn't valid JSON.");
      return;
    }
    setStarting(true);
    try {
      const started = await api.post<{ id: string }>(`/v1/agents/${encodeURIComponent(id)}/runs`, {
        input: parsed,
      });
      window.location.assign(`/runs/${encodeURIComponent(started.id)}`);
    } catch (err) {
      setProblem(
        err instanceof ApiError ? `${err.message}` : err instanceof Error ? err.message : String(err),
      );
      setStarting(false);
    }
  }

  if (problem && !agent) return <p role="alert">{problem}</p>;
  if (!agent) return <p aria-busy="true">Loading the agent…</p>;
  const actions = agent.spec.permissions?.connector_actions ?? [];
  const approvals = (agent.spec.workflow?.nodes ?? []).filter((n) => n.type === "approval");
  return (
    <section>
      <p className="muted small">
        <a href="/">Agents</a> / {agent.agent_id}
      </p>
      <h1>
        {agent.spec.metadata?.name ?? agent.agent_id}{" "}
        <span className="muted small">
          {agent.agent_id}@{agent.version}
        </span>
      </h1>
      {agent.spec.metadata?.description && <p>{agent.spec.metadata.description}</p>}
      <h2>What it may do</h2>
      <ul>
        {actions.length === 0 && <li>It uses no connectors.</li>}
        {actions.map((a) => (
          <li key={a}>
            <code>{a}</code>
          </li>
        ))}
        {agent.spec.permissions?.side_effects && <li>It may change things outside itself.</li>}
        {approvals.map((n) => (
          <li key={n.id}>
            A person with the {(n.approver_roles ?? []).join(" or ")} role approves at <code>{n.id}</code>.
          </li>
        ))}
      </ul>
      <h2>Run it</h2>
      <label className="small muted" htmlFor="input">
        Its input, as JSON
      </label>
      <textarea
        id="input"
        className="json"
        rows={8}
        value={input}
        onChange={(e) => setInput(e.target.value)}
      />
      {problem && <p role="alert">{problem}</p>}
      <button className="primary" onClick={run} disabled={starting}>
        {starting ? "Starting…" : "Run"}
      </button>
    </section>
  );
}
