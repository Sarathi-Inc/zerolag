"use client";

// The tenant's runs (ADR 0013 §7, #169): your own, or everyone's for those who may see
// all runs. Each opens its details, with its trace.

import { useEffect, useState } from "react";
import type { RunSummary } from "@/lib/api";
import { channelName } from "@/lib/channel";
import { Header } from "../header";
import { Status } from "../status";
import { Session, useSession } from "../session";

export default function Runs() {
  return (
    <Session>
      <Header />
      <main className="page">
        <RunList />
      </main>
    </Session>
  );
}

const FILTERS = ["", "running", "waiting", "succeeded", "failed", "cancelled"];

function RunList() {
  const { api } = useSession();
  const [runs, setRuns] = useState<RunSummary[] | null>(null);
  const [status, setStatus] = useState("");
  const [problem, setProblem] = useState<string | null>(null);

  useEffect(() => {
    setRuns(null);
    const query = status ? `?status=${encodeURIComponent(status)}` : "";
    api
      .get<{ runs: RunSummary[] }>(`/v1/runs${query}`)
      .then((r) => setRuns(r.runs))
      .catch((err) => setProblem(err instanceof Error ? err.message : String(err)));
  }, [api, status]);

  return (
    <section>
      <div className="row">
        <h1>Runs</h1>
        <label>
          Show{" "}
          <select value={status} onChange={(e) => setStatus(e.target.value)}>
            {FILTERS.map((f) => (
              <option key={f} value={f}>
                {f || "all"}
              </option>
            ))}
          </select>
        </label>
      </div>
      {problem && <p role="alert">{problem}</p>}
      {!runs ? (
        <p aria-busy="true">Loading runs…</p>
      ) : runs.length === 0 ? (
        <p>No runs{status ? ` that are ${status}` : ""}.</p>
      ) : (
        <table>
          <thead>
            <tr>
              <th>Run</th>
              <th>Agent</th>
              <th>Status</th>
              <th>From</th>
              <th>Started</th>
              <th>Deadline</th>
            </tr>
          </thead>
          <tbody>
            {runs.map((r) => (
              <tr key={r.id}>
                <td>
                  <a href={`/runs/${encodeURIComponent(r.id)}`}>{r.id.slice(-12)}</a>
                </td>
                <td>
                  {r.agent_id}@{r.agent_version}
                </td>
                <td>
                  <Status status={r.status} reason={r.reason} />
                </td>
                <td>{channelName(r.channel)}</td>
                <td>{new Date(r.created_at).toLocaleString()}</td>
                <td>{new Date(r.deadline_at).toLocaleString()}</td>
              </tr>
            ))}
          </tbody>
        </table>
      )}
    </section>
  );
}
