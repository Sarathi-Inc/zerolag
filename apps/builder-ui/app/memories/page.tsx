"use client";

// What agents remember about you (#219): small facts and preferences they stored. Confirm
// the pending ones so agents may use them, correct anything wrong, delete what you like.
// Nobody else sees these: admins see only how many there are.

import { useCallback, useEffect, useState } from "react";
import { byAgent, type Memory } from "@/lib/memory";
import { Header } from "../header";
import { Session, useSession } from "../session";

export default function Memories() {
  return (
    <Session>
      <Header />
      <main className="page">
        <MemoryList />
      </main>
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

  async function act(step: () => Promise<unknown>) {
    setProblem(null);
    try {
      await step();
      setEditing(null);
      await load();
    } catch (err) {
      setProblem(message(err));
    }
  }

  const id = (m: Memory) => encodeURIComponent(m.id);
  return (
    <section>
      <h1>What agents remember about you</h1>
      <p className="muted">
        Small facts and preferences agents stored while working for you. Only you see them.
        Agents use a pending one only after you confirm it.
      </p>
      {problem && <p role="alert">{problem}</p>}
      {memories === null ? (
        <p aria-busy="true">Loading…</p>
      ) : memories.length === 0 ? (
        <p>Nothing yet.</p>
      ) : (
        byAgent(memories).map(([agent, list]) => (
          <div key={agent}>
            <h2>
              {agent}{" "}
              <button
                className="small"
                onClick={() => act(() => api.del(`/v1/memories?agent=${encodeURIComponent(agent)}`))}
              >
                Forget all from this agent
              </button>
            </h2>
            <table>
              <thead>
                <tr>
                  <th>What it remembers</th>
                  <th>Kind</th>
                  <th>Status</th>
                  <th />
                </tr>
              </thead>
              <tbody>
                {list.map((m) => (
                  <tr key={m.id}>
                    <td>
                      {editing?.id === m.id ? (
                        <textarea
                          rows={2}
                          maxLength={2000}
                          value={editing.text}
                          onChange={(e) => setEditing({ id: m.id, text: e.target.value })}
                        />
                      ) : (
                        m.content
                      )}
                      <div className="muted small">
                        {m.source === "user" ? "Corrected by you" : "Stored by the agent"} · kept
                        until {new Date(m.expires_at).toLocaleDateString()}
                      </div>
                    </td>
                    <td>{m.category}</td>
                    <td>
                      <span className={`badge ${m.status === "active" ? "ok" : "info"}`}>
                        {m.status === "active" ? "In use" : "Waiting for you"}
                      </span>
                    </td>
                    <td>
                      {m.status === "pending_confirmation" && (
                        <button onClick={() => act(() => api.post(`/v1/memories/${id(m)}/confirm`))}>
                          Confirm
                        </button>
                      )}{" "}
                      {editing?.id === m.id ? (
                        <button
                          onClick={() =>
                            act(() => api.patch(`/v1/memories/${id(m)}`, { content: editing.text }))
                          }
                        >
                          Save
                        </button>
                      ) : (
                        <button onClick={() => setEditing({ id: m.id, text: m.content })}>Correct</button>
                      )}{" "}
                      <button onClick={() => act(() => api.del(`/v1/memories/${id(m)}`))}>Delete</button>
                    </td>
                  </tr>
                ))}
              </tbody>
            </table>
          </div>
        ))
      )}
    </section>
  );
}
