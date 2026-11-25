"use client";

// Chatting with a chat agent (ADR 0020, #251): your conversations with it, the messages,
// and each reply appearing as the model writes it. Each message is one run; a run that
// waits for an approval shows it here, and someone who may approve it can.

import { useParams, useRouter, useSearchParams } from "next/navigation";
import { useCallback, useEffect, useReducer, useRef, useState } from "react";
import { ApiError } from "@/lib/api";
import { currentUser } from "@/lib/auth";
import { follow, onEvent, type ChatMessage, type ChatState, type ConversationView, type StreamEvent } from "@/lib/chat";
import { Header } from "../../../header";
import { Session, useSession } from "../../../session";

export default function Chat() {
  return (
    <Session>
      <Header />
      <main className="page">
        <ChatPage />
      </main>
    </Session>
  );
}

interface AgentView {
  agent_id: string;
  version: string;
  spec: { metadata?: { name?: string; description?: string }; chat?: { reply: string } };
}

function ChatPage() {
  const { id } = useParams<{ id: string }>();
  const params = useSearchParams();
  const router = useRouter();
  const { api } = useSession();
  const [agent, setAgent] = useState<AgentView | null>(null);
  const [conversations, setConversations] = useState<ConversationView[]>([]);
  const [problem, setProblem] = useState<string | null>(null);
  const selected = params.get("c");

  const load = useCallback(async () => {
    const all = await api.get<{ conversations: ConversationView[] }>("/v1/conversations");
    setConversations(all.conversations.filter((c) => c.agent_id === id));
  }, [api, id]);

  useEffect(() => {
    api
      .get<AgentView>(`/v1/agents/${encodeURIComponent(id)}`)
      .then(setAgent)
      .catch((err) => setProblem(err instanceof Error ? err.message : String(err)));
    load().catch(() => {});
  }, [api, id, load]);

  async function start() {
    setProblem(null);
    try {
      const made = await api.post<ConversationView>(`/v1/agents/${encodeURIComponent(id)}/conversations`, {});
      await load();
      router.push(`/agents/${encodeURIComponent(id)}/chat?c=${encodeURIComponent(made.id)}`);
    } catch (err) {
      setProblem(err instanceof Error ? err.message : String(err));
    }
  }

  if (problem && !agent) return <p role="alert">{problem}</p>;
  if (!agent) return <p aria-busy="true">Loading the agent…</p>;
  if (!agent.spec.chat) {
    return (
      <p role="note">
        {agent.agent_id} isn&apos;t a chat agent: <a href={`/agents/${encodeURIComponent(id)}`}>run it</a> instead.
      </p>
    );
  }
  return (
    <section className="chat">
      <p className="muted small">
        <a href="/">Agents</a> / <a href={`/agents/${encodeURIComponent(id)}`}>{agent.agent_id}</a> / chat
      </p>
      <h1>{agent.spec.metadata?.name ?? agent.agent_id}</h1>
      <div className="chat-layout">
        <nav aria-label="Your conversations" className="chat-list">
          <button className="primary" onClick={start}>
            New conversation
          </button>
          <ul>
            {conversations.map((c) => (
              <li key={c.id}>
                <a
                  href={`/agents/${encodeURIComponent(id)}/chat?c=${encodeURIComponent(c.id)}`}
                  aria-current={c.id === selected ? "page" : undefined}
                >
                  {new Date(c.last_message_at ?? c.created_at).toLocaleString()}
                </a>{" "}
                <span className="muted small">{c.messages === 1 ? "1 message" : `${c.messages} messages`}</span>
              </li>
            ))}
          </ul>
          <p className="muted small">Conversations are kept 30 days after their last message, unless your organisation says otherwise.</p>
        </nav>
        {selected ? (
          <Conversation key={selected} id={selected} onChange={load} />
        ) : (
          <p className="muted">Start a conversation, or pick one.</p>
        )}
      </div>
      {problem && <p role="alert">{problem}</p>}
    </section>
  );
}

type Loaded = { event: "load"; data: { messages: ChatMessage[]; answering: string | null } };

function chatReducer(state: ChatState, action: StreamEvent | Loaded): ChatState {
  if (action.event === "load") {
    const { messages, answering } = (action as Loaded).data;
    return { messages, draft: answering ? state.draft : "", answering };
  }
  return onEvent(state, action as StreamEvent);
}

interface RunView {
  status: string;
  pending: { kind?: string; instance: string; payload_hash: string; approver_roles?: string[]; payload?: unknown }[];
}

function Conversation({ id, onChange }: { id: string; onChange: () => void }) {
  const { api, me } = useSession();
  const [state, dispatch] = useReducer(chatReducer, { messages: [], draft: "", answering: null });
  const [text, setText] = useState("");
  const [problem, setProblem] = useState<string | null>(null);
  const [run, setRun] = useState<RunView | null>(null);
  const [gone, setGone] = useState(false);
  const end = useRef<HTMLDivElement>(null);

  const refresh = useCallback(async () => {
    try {
      const got = await api.get<ConversationView & { messages: ChatMessage[] }>(`/v1/conversations/${encodeURIComponent(id)}`);
      dispatch({ event: "load", data: { messages: got.messages, answering: got.answering } });
    } catch (err) {
      if (err instanceof ApiError && err.status === 404) setGone(true);
      else setProblem(err instanceof Error ? err.message : String(err));
    }
  }, [api, id]);

  // The stream, open for as long as the page is: the server ends it every few minutes.
  useEffect(() => {
    const stop = new AbortController();
    const token = async () => (await currentUser())?.access_token ?? null;
    (async () => {
      await refresh();
      while (!stop.signal.aborted) {
        try {
          await follow(id, token, (e) => {
            dispatch(e);
            if (e.event === "reply") void refresh().then(onChange);
          }, stop.signal);
        } catch {
          if (stop.signal.aborted) return;
          await new Promise((r) => setTimeout(r, 3000));
        }
      }
    })();
    return () => stop.abort();
  }, [id, refresh, onChange]);

  // An answer that waits on a person: the run says on whom (approvals inline).
  useEffect(() => {
    if (!state.answering) {
      setRun(null);
      return;
    }
    const answering = state.answering;
    const look = async () => {
      try {
        setRun(await api.get<RunView>(`/v1/runs/${encodeURIComponent(answering)}`));
      } catch {
        setRun(null);
      }
    };
    void look();
    const every = setInterval(look, 3000);
    return () => clearInterval(every);
  }, [api, state.answering]);

  // A block, not an expression: Chrome's scrollIntoView returns a Promise, and an effect's
  // return value is its cleanup.
  useEffect(() => {
    end.current?.scrollIntoView({ block: "end" });
  }, [state.messages.length, state.draft]);

  async function send() {
    const message = text.trim();
    if (!message) return;
    setProblem(null);
    setText("");
    dispatch({
      event: "load",
      data: { messages: [...state.messages, { role: "user", text: message, at: new Date().toISOString(), state: "pending" }], answering: state.answering },
    });
    try {
      await api.post(`/v1/conversations/${encodeURIComponent(id)}/messages?wait=0`, { message });
    } catch (err) {
      setText(message);
      setProblem(
        err instanceof ApiError && err.code === "conversation_busy"
          ? "It's still answering your last message: wait for it, then send this."
          : err instanceof Error
            ? err.message
            : String(err),
      );
      await refresh();
    }
  }

  async function decide(instance: string, payloadHash: string, decision: "approved" | "rejected") {
    if (!state.answering) return;
    try {
      await api.post(`/v1/runs/${encodeURIComponent(state.answering)}/approvals/${encodeURIComponent(instance)}`, {
        decision,
        payload_hash: payloadHash,
      });
    } catch (err) {
      setProblem(err instanceof Error ? err.message : String(err));
    }
  }

  if (gone) return <p role="note">This conversation is gone: it was deleted, or it expired.</p>;
  const approvals = (run?.status === "waiting" ? run.pending : []).filter((p) => p.kind === undefined || p.kind === "approval");
  return (
    <div className="chat-pane">
      <ol className="chat-messages" aria-live="polite">
        {state.messages.map((m, i) => (
          <li key={m.seq ?? `pending-${i}`} className={`chat-message ${m.role}`}>
            <span className="muted small">{m.role === "user" ? "You" : "Agent"}</span>
            <p>{m.text}</p>
            {m.state === "unanswered" && <p className="muted small">No reply: the run didn&apos;t finish.</p>}
          </li>
        ))}
        {state.answering && (
          <li className="chat-message agent" aria-busy={state.draft ? undefined : "true"}>
            <span className="muted small">Agent</span>
            <p>{state.draft || "…"}</p>
          </li>
        )}
      </ol>
      {approvals.map((p) => {
        const mine = (p.approver_roles ?? []).some((r) => me.approver_roles.includes(r));
        return (
          <div key={p.instance} className="chat-approval" role="status">
            <p>
              It waits for a person with the {(p.approver_roles ?? []).join(" or ")} role to approve <code>{p.instance}</code>:
            </p>
            <pre className="json">{JSON.stringify(p.payload, null, 2)}</pre>
            {mine ? (
              <p>
                <button className="primary" onClick={() => decide(p.instance, p.payload_hash, "approved")}>
                  Approve
                </button>{" "}
                <button onClick={() => decide(p.instance, p.payload_hash, "rejected")}>Reject</button>
              </p>
            ) : (
              <p className="muted small">You can&apos;t approve it: it&apos;s in the approvals inbox for those who can.</p>
            )}
          </div>
        );
      })}
      <div ref={end} />
      <form
        className="chat-input"
        onSubmit={(e) => {
          e.preventDefault();
          void send();
        }}
      >
        <label className="sr-only" htmlFor="chat-message">
          Your message
        </label>
        <textarea
          id="chat-message"
          rows={2}
          maxLength={8000}
          value={text}
          placeholder="Write a message"
          onChange={(e) => setText(e.target.value)}
          onKeyDown={(e) => {
            if (e.key === "Enter" && !e.shiftKey) {
              e.preventDefault();
              void send();
            }
          }}
        />
        <button className="primary" type="submit" disabled={!text.trim() || Boolean(state.answering)}>
          Send
        </button>
      </form>
      {problem && <p role="alert">{problem}</p>}
    </div>
  );
}
