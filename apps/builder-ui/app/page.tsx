"use client";

// Home: your tenant's agents, what's waiting for approval, and a way to describe a new one.
// The describe box starts a builder session and hands the text over (lib/handoff.ts).

import { useEffect, useState } from "react";
import { AgentMark } from "@/components/AgentMark";
import { AppShell, useApprovals } from "@/components/AppShell";
import { Button } from "@/components/Button";
import { EmptyState } from "@/components/EmptyState";
import { List, Row } from "@/components/List";
import { PageHeader } from "@/components/PageHeader";
import { Skeleton } from "@/components/Skeleton";
import { Status } from "@/components/Status";
import type { AgentSummary } from "@/lib/api";
import { describeBoxShown, stashMessage } from "@/lib/handoff";
import { exactTime, relativeTime } from "@/lib/time";
import { summaryText, waitingByAgent } from "@/lib/waiting";
import { Session, useSession } from "./session";

export default function Home() {
  return (
    <Session>
      <AppShell>
        <Agents />
      </AppShell>
    </Session>
  );
}

function Agents() {
  const { api, me } = useSession();
  const approvals = useApprovals();
  const [agents, setAgents] = useState<AgentSummary[] | null>(null);
  const [problem, setProblem] = useState<string | null>(null);
  const builds = describeBoxShown(me.roles);

  useEffect(() => {
    api
      .get<{ agents: AgentSummary[] }>("/v1/agents")
      .then((r) => setAgents(r.agents))
      .catch((err) => setProblem(err instanceof Error ? err.message : String(err)));
  }, [api]);

  const waiting = waitingByAgent(approvals);
  const waitingTotal = approvals ? approvals.length : null;

  return (
    <>
      <PageHeader
        title="Your agents"
        description={agents ? summaryText(agents.length, waitingTotal) : " "}
      />
      {builds && <Describe />}
      {problem ? (
        <p role="alert" className="alert">
          Couldn&apos;t load your agents: {problem}
        </p>
      ) : !agents ? (
        <Skeleton label="Loading your agents" rows={4} />
      ) : agents.length === 0 ? (
        <EmptyState
          title={
            builds
              ? "No agents yet. Describe one above to build it."
              : "No agents yet. Someone with the owner or publisher role can build one."
          }
        />
      ) : (
        <List label="Agents">
          {agents.map((a) => {
            const n = waiting.get(a.agent_id) ?? 0;
            return (
              <Row
                key={a.agent_id}
                href={`/agents/${encodeURIComponent(a.agent_id)}`}
                mark={<AgentMark id={a.agent_id} />}
                title={a.agent_id}
                detail={
                  <span title={exactTime(a.published_at)}>
                    v{a.version}, published {relativeTime(a.published_at)}
                    {a.published_by === me.principal_id ? " by you" : ""}
                  </span>
                }
                trailing={n > 0 ? <Status tone="wait">{n} waiting</Status> : undefined}
              />
            );
          })}
        </List>
      )}
    </>
  );
}

function Describe() {
  const { api } = useSession();
  const [text, setText] = useState("");
  const [starting, setStarting] = useState(false);
  const [problem, setProblem] = useState<string | null>(null);

  async function start() {
    const t = text.trim();
    if (!t || starting) return;
    setStarting(true);
    setProblem(null);
    try {
      const made = await api.post<{ id: string }>("/v1/builder/sessions");
      stashMessage(sessionStorage, t);
      window.location.assign(`/builder/${encodeURIComponent(made.id)}`);
    } catch (err) {
      setProblem(err instanceof Error ? err.message : String(err));
      setStarting(false);
    }
  }

  return (
    <form
      className="describe"
      onSubmit={(e) => {
        e.preventDefault();
        void start();
      }}
    >
      <label htmlFor="describe" className="sr-only">
        Describe a new agent
      </label>
      <textarea
        id="describe"
        rows={2}
        maxLength={8000}
        value={text}
        onChange={(e) => setText(e.target.value)}
        onKeyDown={(e) => {
          if (e.key === "Enter" && (e.metaKey || e.ctrlKey)) void start();
        }}
        placeholder="Describe a new agent: “When an invoice arrives by email, check it and…”"
        aria-describedby={problem ? "describe-problem" : "describe-hint"}
      />
      <div className="describe-foot">
        <span id="describe-hint" className="muted small">
          The builder asks what it needs, then shows everything the agent may do before you publish.
        </span>
        <Button type="submit" variant="primary" disabled={!text.trim() || starting}>
          {starting ? "Starting…" : "Build"}
        </Button>
      </div>
      {problem && (
        <p id="describe-problem" role="alert" className="field-error">
          Couldn&apos;t start a builder session: {problem}
        </p>
      )}
    </form>
  );
}
