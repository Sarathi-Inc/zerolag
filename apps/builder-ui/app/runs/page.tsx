"use client";

// The tenant's runs (ADR 0013 §7, #169): your own, or everyone's for those who may see
// all runs. Each opens its details, with its trace.

import { useEffect, useState } from "react";
import type { RunSummary } from "@/lib/api";
import { channelName } from "@/lib/channel";
import { AppShell } from "@/components/AppShell";
import { AgentMark } from "@/components/AgentMark";
import { ButtonLink } from "@/components/Button";
import { EmptyState } from "@/components/EmptyState";
import { List, Row } from "@/components/List";
import { PageHeader } from "@/components/PageHeader";
import { Skeleton } from "@/components/Skeleton";
import { exactTime, relativeTime } from "@/lib/time";
import { RunStatus } from "../status";
import { Session, useSession } from "../session";

export default function Runs() {
  return (
    <Session>
      <AppShell>
        <RunList />
      </AppShell>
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
    <>
      <PageHeader
        title="Runs"
        description="Your runs, or everyone's if your role may see them all. Newest first."
        actions={
          <label className="inline-field">
            <span>Show</span>
            <select value={status} onChange={(e) => setStatus(e.target.value)}>
              {FILTERS.map((f) => (
                <option key={f} value={f}>
                  {f ? f[0].toUpperCase() + f.slice(1) : "All"}
                </option>
              ))}
            </select>
          </label>
        }
      />
      {problem && (
        <p role="alert" className="alert">
          {problem}
        </p>
      )}
      {!runs ? (
        <Skeleton label="Loading runs" rows={5} />
      ) : runs.length === 0 ? (
        <EmptyState
          title={status ? `No runs that are ${status}.` : "No runs yet. Run an agent from its page."}
          action={!status && <ButtonLink href="/">See agents</ButtonLink>}
        />
      ) : (
        <List label="Runs" className="list-joined">
          {runs.map((r) => {
            const open = r.status === "running" || r.status === "waiting";
            return (
              <Row
                key={r.id}
                href={`/runs/${encodeURIComponent(r.id)}`}
                mark={<AgentMark id={r.agent_id} />}
                title={
                  <>
                    {r.agent_id}
                    <span className="run-id">@{r.agent_version}, run …{r.id.slice(-12)}</span>
                  </>
                }
                detail={
                  <>
                    From {channelName(r.channel)}, started{" "}
                    <span title={exactTime(r.created_at)}>{relativeTime(r.created_at)}</span>
                    {open && (
                      <>
                        , deadline <span title={exactTime(r.deadline_at)}>{relativeTime(r.deadline_at)}</span>
                      </>
                    )}
                  </>
                }
                trailing={<RunStatus status={r.status} reason={r.reason} />}
              />
            );
          })}
        </List>
      )}
    </>
  );
}
