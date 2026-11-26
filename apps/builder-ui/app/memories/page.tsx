"use client";

// What agents remember about you (#219): small facts and preferences they stored. Confirm
// the pending ones so agents may use them, correct anything wrong, delete what you like.
// Nobody else sees these: admins see only how many there are.

import { useCallback, useEffect, useState } from "react";
import { byAgent, type Memory } from "@/lib/memory";
import { AgentMark } from "@/components/AgentMark";
import { AppShell } from "@/components/AppShell";
import { Button } from "@/components/Button";
import { ConfirmDialog } from "@/components/ConfirmDialog";
import { EmptyState } from "@/components/EmptyState";
import { List, Row } from "@/components/List";
import { PageHeader } from "@/components/PageHeader";
import { Panel } from "@/components/Panel";
import { Skeleton } from "@/components/Skeleton";
import { Status } from "@/components/Status";
import { useToast } from "@/components/Toast";
import { Session, useSession } from "../session";

export default function Memories() {
  return (
    <Session>
      <AppShell>
        <MemoryList />
      </AppShell>
    </Session>
  );
}

function message(err: unknown): string {
  return err instanceof Error ? err.message : String(err);
}

function MemoryList() {
  const { api } = useSession();
  const [memories, setMemories] = useState<Memory[] | null>(null);
  const [editing, setEditing] = useState<{ id: string; text: string } | null>(null);
  const [problem, setProblem] = useState<string | null>(null);
  const [asking, setAsking] = useState<{ kind: "one"; memory: Memory } | { kind: "agent"; agent: string } | null>(null);
  const [busy, setBusy] = useState(false);
  const toast = useToast();

  const load = useCallback(async () => {
    try {
      setMemories((await api.get<{ memories: Memory[] }>("/v1/memories")).memories);
    } catch (err) {
      setProblem(message(err));
    }
  }, [api]);

  useEffect(() => {
    load();
  }, [load]);

  async function act(step: () => Promise<unknown>): Promise<boolean> {
    setProblem(null);
    try {
      await step();
      setEditing(null);
      await load();
      return true;
    } catch (err) {
      setProblem(message(err));
      return false;
    }
  }

  async function forget() {
    if (!asking) return;
    setBusy(true);
    const ok = await act(() =>
      asking.kind === "one"
        ? api.del(`/v1/memories/${id(asking.memory)}`)
        : api.del(`/v1/memories?agent=${encodeURIComponent(asking.agent)}`),
    );
    setBusy(false);
    const kind = asking.kind;
    setAsking(null);
    if (ok) toast(kind === "one" ? "Deleted" : "Forgotten");
  }

  const id = (m: Memory) => encodeURIComponent(m.id);
  return (
    <>
      <PageHeader
        title="What agents remember about you"
        description="Small facts and preferences agents stored while working for you. Only you see them. Agents use a pending one only after you confirm it."
      />
      {problem && (
        <p role="alert" className="alert">
          {problem}
        </p>
      )}
      {memories === null ? (
        <Skeleton label="Loading memories" rows={3} />
      ) : memories.length === 0 ? (
        <EmptyState title="Nothing yet. When an agent remembers something for you, it shows here for you to check." />
      ) : (
        byAgent(memories).map(([agent, list]) => (
          <Panel
            key={agent}
            title={
              <span className="panel-agent">
                <AgentMark id={agent} size={28} />
                {agent}
              </span>
            }
            labelledBy={`memories-${agent}`}
            actions={
              <Button size="sm" variant="quiet" onClick={() => setAsking({ kind: "agent", agent })}>
                Forget all from this agent
              </Button>
            }
          >
            <List label={`What ${agent} remembers`} className="list-joined">
              {list.map((m) => (
                <Row
                  key={m.id}
                  title={
                    editing?.id === m.id ? (
                      <textarea
                        className="memory-edit"
                        aria-label="Correct what it remembers"
                        rows={2}
                        maxLength={2000}
                        value={editing.text}
                        onChange={(e) => setEditing({ id: m.id, text: e.target.value })}
                      />
                    ) : (
                      <span className="memory-text">{m.content}</span>
                    )
                  }
                  detail={
                    <>
                      {m.category}. {m.source === "user" ? "Corrected by you" : "Stored by the agent"}, kept until{" "}
                      {new Date(m.expires_at).toLocaleDateString()}
                    </>
                  }
                  trailing={
                    <>
                      <Status tone={m.status === "active" ? "ok" : "wait"}>
                        {m.status === "active" ? "In use" : "Waiting for you"}
                      </Status>
                      {m.status === "pending_confirmation" && (
                        <Button size="sm" variant="primary" onClick={() => act(() => api.post(`/v1/memories/${id(m)}/confirm`))}>
                          Confirm
                        </Button>
                      )}
                      {editing?.id === m.id ? (
                        <Button
                          size="sm"
                          onClick={() => act(() => api.patch(`/v1/memories/${id(m)}`, { content: editing.text }))}
                        >
                          Save
                        </Button>
                      ) : (
                        <Button size="sm" onClick={() => setEditing({ id: m.id, text: m.content })}>
                          Correct
                        </Button>
                      )}
                      <Button size="sm" variant="quiet" onClick={() => setAsking({ kind: "one", memory: m })}>
                        Delete
                      </Button>
                    </>
                  }
                />
              ))}
            </List>
          </Panel>
        ))
      )}
      <ConfirmDialog
        open={asking !== null}
        title={asking?.kind === "agent" ? `Forget everything ${asking.agent} remembers?` : "Delete this memory?"}
        body={
          asking?.kind === "agent" ? (
            <p>Every memory it stored for you is deleted. It starts from nothing next time.</p>
          ) : (
            <>
              <p className="quote">{asking?.kind === "one" ? asking.memory.content : ""}</p>
              <p>The agent won&apos;t remember this any more.</p>
            </>
          )
        }
        confirmLabel={asking?.kind === "agent" ? "Forget all" : "Delete"}
        busy={busy}
        onConfirm={forget}
        onCancel={() => setAsking(null)}
      />
    </>
  );
}
