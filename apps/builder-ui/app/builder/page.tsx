"use client";

// Your builder sessions, and a new one (ADR 0013 §7, #168).

import { useEffect, useState } from "react";
import type { SessionSummary } from "@/lib/api";
import { canBuild } from "../header";
import { Plus } from "lucide-react";
import { AgentMark } from "@/components/AgentMark";
import { AppShell } from "@/components/AppShell";
import { Button } from "@/components/Button";
import { EmptyState } from "@/components/EmptyState";
import { List, Row } from "@/components/List";
import { PageHeader } from "@/components/PageHeader";
import { Skeleton } from "@/components/Skeleton";
import { Status } from "@/components/Status";
import { exactTime, relativeTime } from "@/lib/time";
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
      <>
        <PageHeader title="Build an agent" />
        <EmptyState title="Building agents needs the owner or publisher role. Ask an owner of your tenant." />
      </>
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
    <>
      <PageHeader
        title="Build an agent"
        description="Describe what the agent should do. The builder asks what it needs to know, drafts the agent and its tests, and shows you everything it would be allowed to do before you publish."
        actions={
          <Button variant="primary" onClick={start} disabled={starting}>
            <Plus size={16} aria-hidden="true" />
            {starting ? "Starting…" : "New agent"}
          </Button>
        }
      />
      {problem && (
        <p role="alert" className="alert">
          {problem}
        </p>
      )}
      {!sessions ? (
        <Skeleton label="Loading your sessions" rows={3} />
      ) : sessions.length === 0 ? (
        <EmptyState title="No sessions yet. Start one with New agent." />
      ) : (
        <>
          <h2 className="list-heading">Your sessions</h2>
          <List label="Your builder sessions">
            {sessions.map((s) => (
              <Row
                key={s.id}
                href={`/builder/${encodeURIComponent(s.id)}`}
                mark={<AgentMark id={s.published ? s.published.split("@")[0] : s.id} />}
                title={s.title ?? "Untitled"}
                detail={
                  <span title={exactTime(s.updated_at)}>
                    {s.turns} {s.turns === 1 ? "turn" : "turns"}, {Number(s.cost_credits).toFixed(2)} credits,
                    updated {relativeTime(s.updated_at)}
                    {s.published ? `. Published as ${s.published}` : ""}
                  </span>
                }
                trailing={
                  s.published ? (
                    <Status tone="ok" title={s.published}>
                      Published
                    </Status>
                  ) : s.status === "open" ? (
                    <Status tone="wait">Open</Status>
                  ) : (
                    <Status tone="neutral">Closed</Status>
                  )
                }
              />
            ))}
          </List>
        </>
      )}
    </>
  );
}
