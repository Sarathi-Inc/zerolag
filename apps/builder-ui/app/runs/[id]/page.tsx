"use client";

// One run (#169): its status and why, its deadline, what it cost, what it waits on, its
// result, the files it made (#271), its trace; and cancelling it.

import { useParams } from "next/navigation";
import { useCallback, useEffect, useState } from "react";
import type { RunView } from "@/lib/api";
import { channelName } from "@/lib/channel";
import { filesIn, sizeText, type FileRef } from "@/lib/files";
import { traceUrl } from "@/lib/traces";
import { Header } from "../../header";
import { Session, useSession } from "../../session";
import { Status } from "../../status";

export default function Run() {
  return (
    <Session>
      <Header />
      <main className="page">
        <RunDetails />
      </main>
    </Session>
  );
}

function RunDetails() {
  const { id } = useParams<{ id: string }>();
  const { api } = useSession();
  const [run, setRun] = useState<RunView | null>(null);
  const [result, setResult] = useState<unknown>(null);
  const [problem, setProblem] = useState<string | null>(null);
  const path = `/v1/runs/${encodeURIComponent(id)}`;

  const load = useCallback(async () => {
    const view = await api.get<RunView>(path);
    setRun(view);
    if (view.status === "succeeded") {
      const r = await api.get<{ output?: unknown }>(`${path}/result`);
      setResult(r.output ?? null);
    }
  }, [api, path]);

  useEffect(() => {
    load().catch((err) => setProblem(err instanceof Error ? err.message : String(err)));
  }, [load]);

  // While it's running, follow it: it may pause for an approval, then finish.
  const live = run?.status === "running" || run?.status === "waiting";
  useEffect(() => {
    if (!live) return;
    const timer = setInterval(() => {
      load().catch(() => undefined);
    }, 4000);
    return () => clearInterval(timer);
  }, [live, load]);

  async function download(file: FileRef) {
    setProblem(null);
    try {
      const { blob, name } = await api.download(`/v1/files/${encodeURIComponent(file.file_id)}/content`);
      const url = URL.createObjectURL(blob);
      const link = document.createElement("a");
      link.href = url;
      link.download = name || file.name;
      document.body.appendChild(link);
      link.click();
      link.remove();
      setTimeout(() => URL.revokeObjectURL(url), 60_000);
    } catch (err) {
      setProblem(err instanceof Error ? err.message : String(err));
    }
  }

  async function cancel() {
    setProblem(null);
    try {
      setRun(await api.post<RunView>(`${path}/cancel`));
    } catch (err) {
      setProblem(err instanceof Error ? err.message : String(err));
    }
  }

  if (problem && !run) return <p role="alert">{problem}</p>;
  if (!run) return <p aria-busy="true">Loading the run…</p>;
  const open = run.status === "running" || run.status === "waiting";
  const files = filesIn(result);
  return (
    <section>
      <p className="muted small">
        <a href="/runs">Runs</a> / {run.id}
      </p>
      <h1>
        {run.agent_id}@{run.agent_version} <Status status={run.status} reason={run.reason} />
      </h1>
      <table className="facts">
        <tbody>
          <tr>
            <th>Started</th>
            <td>{new Date(run.started_at).toLocaleString()}</td>
          </tr>
          <tr>
            <th>Deadline</th>
            <td>{new Date(run.deadline_at).toLocaleString()}</td>
          </tr>
          <tr>
            <th>By</th>
            <td>{run.principal_id}</td>
          </tr>
          <tr>
            <th>Started from</th>
            <td>{channelName(run.channel)}</td>
          </tr>
          <tr>
            <th>Cost</th>
            <td>
              {run.charges
                ? `${Number(run.charges.charged).toFixed(4)} credits charged` +
                  (Number(run.charges.held) ? `, ${Number(run.charges.held).toFixed(4)} held` : "")
                : `${run.usage.cost_credits.toFixed(4)} credits`}{" "}
              · {run.usage.tokens} tokens · {run.usage.connector_calls} connector calls
            </td>
          </tr>
          <tr>
            <th>Trace</th>
            <td>
              <a href={traceUrl(run.id)} target="_blank" rel="noreferrer">
                Open in Jaeger
              </a>
            </td>
          </tr>
        </tbody>
      </table>
      {run.error && (
        <p role="alert">
          {run.error.code}: {run.error.message}
        </p>
      )}
      {run.pending.length > 0 && (
        <>
          <h2>Waiting on</h2>
          <ul>
            {run.pending.map((p) => (
              <li key={p.instance}>
                {p.kind === "approval"
                  ? `an approval at ${p.node_id}, from ${(p.approver_roles ?? []).join(" or ")}`
                  : `a signal (${p.signal}) at ${p.node_id}`}
                {p.kind === "approval" && (
                  <>
                    {" "}
                    · <a href="/approvals">the approvals inbox</a>
                  </>
                )}
              </li>
            ))}
          </ul>
        </>
      )}
      {result !== null && (
        <>
          <h2>Result</h2>
          <pre className="yaml wrap">{JSON.stringify(result, null, 2)}</pre>
        </>
      )}
      {files.length > 0 && (
        <>
          <h2>Files</h2>
          <ul>
            {files.map((f) => (
              <li key={f.file_id}>
                <button onClick={() => download(f)}>Download {f.name}</button>{" "}
                <span className="muted small">
                  {[f.media_type, f.size !== undefined ? sizeText(f.size) : undefined].filter(Boolean).join(", ")}
                </span>
              </li>
            ))}
          </ul>
        </>
      )}
      {problem && <p role="alert">{problem}</p>}
      {open && (
        <button onClick={cancel} className="danger">
          Cancel this run
        </button>
      )}
    </section>
  );
}
