"use client";

// One run (#169): its status and why, its deadline, what it cost, what it waits on, its
// result, the files it made (#271), its trace; and cancelling it.

import { useParams } from "next/navigation";
import { useCallback, useEffect, useState } from "react";
import type { RunView } from "@/lib/api";
import { channelName } from "@/lib/channel";
import { filesIn, sizeText, type FileRef } from "@/lib/files";
import { traceUrl } from "@/lib/traces";
import { AppShell } from "@/components/AppShell";
import { Session, useSession } from "../../session";
import { ChevronRight, Clock, Download, ExternalLink, FileText } from "lucide-react";
import { AgentMark } from "@/components/AgentMark";
import { Button, ButtonLink } from "@/components/Button";
import { CodeBlock } from "@/components/CodeBlock";
import { ConfirmDialog } from "@/components/ConfirmDialog";
import { List, Row } from "@/components/List";
import { PageHeader } from "@/components/PageHeader";
import { Panel } from "@/components/Panel";
import { Skeleton } from "@/components/Skeleton";
import { useToast } from "@/components/Toast";
import { exactTime } from "@/lib/time";
import { RunStatus } from "../../status";

export default function Run() {
  return (
    <Session>
      <AppShell>
        <RunDetails />
      </AppShell>
    </Session>
  );
}

function RunDetails() {
  const { id } = useParams<{ id: string }>();
  const { api } = useSession();
  const [run, setRun] = useState<RunView | null>(null);
  const [result, setResult] = useState<unknown>(null);
  const [problem, setProblem] = useState<string | null>(null);
  const [asking, setAsking] = useState(false);
  const [cancelling, setCancelling] = useState(false);
  const toast = useToast();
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
    setCancelling(true);
    try {
      setRun(await api.post<RunView>(`${path}/cancel`));
      toast("Cancelled");
    } catch (err) {
      setProblem(err instanceof Error ? err.message : String(err));
    } finally {
      setCancelling(false);
      setAsking(false);
    }
  }

  if (problem && !run) return <p role="alert" className="alert">{problem}</p>;
  if (!run) return <Skeleton label="Loading the run" rows={3} />;
  const open = run.status === "running" || run.status === "waiting";
  const files = filesIn(result);
  return (
    <>
      <nav className="crumbs" aria-label="Breadcrumb">
        <a href="/runs">Runs</a>
        <ChevronRight size={14} aria-hidden="true" />
        <span aria-current="page" className="mono-id">{run.id}</span>
      </nav>
      <PageHeader
        mark={<AgentMark id={run.agent_id} size={48} />}
        title={run.agent_id}
        description={
          <span className="run-head">
            <span className="mono-id">
              {run.agent_id}@{run.agent_version}
            </span>
            <RunStatus status={run.status} reason={run.reason} />
          </span>
        }
        actions={
          <ButtonLink variant="secondary" href={traceUrl(run.id)} target="_blank" rel="noreferrer">
            <ExternalLink size={16} aria-hidden="true" />
            Open in Jaeger
          </ButtonLink>
        }
      />
      {run.error && (
        <p role="alert" className="alert">
          {run.error.code}: {run.error.message}
        </p>
      )}
      <Panel>
        <dl className="facts-grid">
          <dt>Started</dt>
          <dd title={exactTime(run.started_at)}>{new Date(run.started_at).toLocaleString()}</dd>
          <dt>Deadline</dt>
          <dd>{new Date(run.deadline_at).toLocaleString()}</dd>
          <dt>By</dt>
          <dd className="mono-id">{run.principal_id}</dd>
          <dt>Started from</dt>
          <dd>{channelName(run.channel)}</dd>
          <dt>Cost</dt>
          <dd className="num">
            {run.charges
              ? `${Number(run.charges.charged).toFixed(4)} credits charged` +
                (Number(run.charges.held) ? `, ${Number(run.charges.held).toFixed(4)} held` : "")
              : `${run.usage.cost_credits.toFixed(4)} credits`}
            , {run.usage.tokens} tokens, {run.usage.connector_calls} connector calls
          </dd>
        </dl>
      </Panel>
      {run.pending.length > 0 && (
        <Panel title="Waiting on" labelledBy="waiting-on">
          <ul className="facts-list">
            {run.pending.map((p) => (
              <li key={p.instance}>
                <Clock size={16} aria-hidden="true" />
                <span>
                  {p.kind === "approval"
                    ? `An approval at ${p.node_id}, from ${(p.approver_roles ?? []).join(" or ")}`
                    : `A signal (${p.signal}) at ${p.node_id}`}
                  {p.kind === "approval" && (
                    <>
                      , in <a href="/approvals">the approvals inbox</a>
                    </>
                  )}
                  .
                </span>
              </li>
            ))}
          </ul>
        </Panel>
      )}
      {result !== null && (
        <Panel title="Result" labelledBy="result">
          <CodeBlock code={JSON.stringify(result, null, 2)} language="json" wrap label="the result" />
        </Panel>
      )}
      {files.length > 0 && (
        <Panel title="Files" labelledBy="files">
          <List label="Files">
            {files.map((f) => (
              <Row
                key={f.file_id}
                mark={<span className="row-icon"><FileText size={18} aria-hidden="true" /></span>}
                title={f.name}
                detail={[f.media_type, f.size !== undefined ? sizeText(f.size) : undefined].filter(Boolean).join(", ")}
                trailing={
                  <Button size="sm" onClick={() => download(f)} aria-label={`Download ${f.name}`}>
                    <Download size={14} aria-hidden="true" />
                    Download
                  </Button>
                }
              />
            ))}
          </List>
        </Panel>
      )}
      {problem && (
        <p role="alert" className="alert">
          {problem}
        </p>
      )}
      {open && (
        <div className="page-foot">
          <Button variant="danger" onClick={() => setAsking(true)}>
            Cancel this run
          </Button>
        </div>
      )}
      <ConfirmDialog
        open={asking}
        title="Cancel this run?"
        body={<p>It stops where it is, and steps it hasn't reached never happen. A cancelled run can't be resumed.</p>}
        confirmLabel="Cancel the run"
        cancelLabel="Keep it running"
        busy={cancelling}
        onConfirm={cancel}
        onCancel={() => setAsking(false)}
      />
    </>
  );
}
