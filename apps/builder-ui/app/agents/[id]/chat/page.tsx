"use client";

// Chatting with a chat agent (ADR 0020, #251): your conversations with it, the messages,
// and each reply appearing as the model writes it. Each message is one run; a run that
// waits for an approval shows it here, and someone who may approve it can.

import { useParams, useRouter, useSearchParams } from "next/navigation";
import { useCallback, useEffect, useReducer, useRef, useState } from "react";
import { ApiError } from "@/lib/api";
import { currentUser } from "@/lib/auth";
import { follow, onEvent, type ChatMessage, type ChatState, type ConversationView, type StreamEvent } from "@/lib/chat";
import { Check, ChevronLeft, ChevronRight, Plus, Send } from "lucide-react";
import { AgentMark } from "@/components/AgentMark";
import { AppShell } from "@/components/AppShell";
import { Button, ButtonLink } from "@/components/Button";
import { CodeBlock } from "@/components/CodeBlock";
import { EmptyState } from "@/components/EmptyState";
import { PageHeader } from "@/components/PageHeader";
import { Skeleton } from "@/components/Skeleton";
import { Status } from "@/components/Status";
import { useToast } from "@/components/Toast";
import { exactTime } from "@/lib/time";
import { Session, useSession } from "../../../session";

export default function Chat() {
  return (
    <Session>
      <AppShell wide>
        <ChatPage />
      </AppShell>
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

  if (problem && !agent) return <p role="alert" className="alert">{problem}</p>;
  if (!agent) return <Skeleton label="Loading the agent" rows={2} />;
  if (!agent.spec.chat) {
    return (
      <EmptyState
        title={`${agent.agent_id} isn't a chat agent.`}
        action={<ButtonLink href={`/agents/${encodeURIComponent(id)}`}>Run it instead</ButtonLink>}
      />
    );
  }
  return (
    <section className="chat-page">
      <nav className="crumbs" aria-label="Breadcrumb">
        <a href="/">Agents</a>
        <ChevronRight size={14} aria-hidden="true" />
        <a href={`/agents/${encodeURIComponent(id)}`}>{agent.agent_id}</a>
        <ChevronRight size={14} aria-hidden="true" />
        <span aria-current="page">Chat</span>
      </nav>
      <PageHeader mark={<AgentMark id={agent.agent_id} size={48} />} title={agent.spec.metadata?.name ?? agent.agent_id} />
      <div className="chat-layout" data-selected={selected ? "true" : "false"}>
        <nav aria-label="Your conversations" className="chat-list">
          <Button variant="primary" onClick={start} className="chat-new">
            <Plus size={16} aria-hidden="true" />
            New conversation
          </Button>
          <ul>
            {conversations.map((c) => (
              <li key={c.id}>
                <a
                  href={`/agents/${encodeURIComponent(id)}/chat?c=${encodeURIComponent(c.id)}`}
                  aria-current={c.id === selected ? "page" : undefined}
                >
                  <span title={exactTime(c.last_message_at ?? c.created_at)}>
                    {new Date(c.last_message_at ?? c.created_at).toLocaleString()}
                  </span>
                  <span className="muted small">{c.messages === 1 ? "1 message" : `${c.messages} messages`}</span>
                </a>
              </li>
            ))}
          </ul>
          <p className="muted small">Conversations are kept 30 days after their last message, unless your organisation says otherwise.</p>
        </nav>
        <div className="chat-main">
          {selected && (
            <a className="chat-back" href={`/agents/${encodeURIComponent(id)}/chat`}>
              <ChevronLeft size={16} aria-hidden="true" />
              All conversations
            </a>
          )}
          {selected ? (
            <Conversation key={selected} id={selected} onChange={load} />
          ) : (
            <EmptyState title="Start a conversation, or pick one." />
          )}
        </div>
      </div>
      {problem && (
        <p role="alert" className="alert">
          {problem}
        </p>
      )}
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
  const toast = useToast();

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
      toast(decision === "approved" ? "Approved" : "Rejected");
    } catch (err) {
      setProblem(err instanceof Error ? err.message : String(err));
    }
  }

  if (gone) return <EmptyState title="This conversation is gone: it was deleted, or it expired." />;
  const approvals = (run?.status === "waiting" ? run.pending : []).filter((p) => p.kind === undefined || p.kind === "approval");
  return (
    <div className="chat-pane">
      <ol className="chat-messages" aria-live="polite">
        {state.messages.map((m, i) => (
          <li key={m.seq ?? `pending-${i}`} className={`chat-message ${m.role}`}>
            <span className="sr-only">{m.role === "user" ? "You" : "Agent"}: </span>
            <p>{m.text}</p>
            {m.state === "unanswered" && <p className="muted small">No reply: the run didn&apos;t finish.</p>}
          </li>
        ))}
        {state.answering && (
          <li className="chat-message agent" aria-busy={state.draft ? undefined : "true"}>
            <span className="sr-only">Agent: </span>
            <p>{state.draft || <span className="typing" aria-label="Answering">…</span>}</p>
          </li>
        )}
      </ol>
      {approvals.map((p) => {
        const mine = (p.approver_roles ?? []).some((r) => me.approver_roles.includes(r));
        return (
          <div key={p.instance} className="chat-approval" role="status">
            <p>
              <Status tone="wait">Waiting</Status> It waits for a person with the{" "}
              {(p.approver_roles ?? []).join(" or ")} role to approve <code>{p.instance}</code>:
            </p>
            <CodeBlock code={JSON.stringify(p.payload, null, 2)} language="json" wrap label="The action to approve" />
            {mine ? (
              <div className="approval-actions">
                <Button variant="danger" onClick={() => decide(p.instance, p.payload_hash, "rejected")}>
                  Reject
                </Button>
                <Button variant="primary" className="push-end" onClick={() => decide(p.instance, p.payload_hash, "approved")}>
                  <Check size={16} aria-hidden="true" />
                  Approve
                </Button>
              </div>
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
        <Button variant="primary" type="submit" disabled={!text.trim() || Boolean(state.answering)} aria-label="Send">
          <Send size={16} aria-hidden="true" />
          <span className="send-word">Send</span>
        </Button>
      </form>
      {problem && (
        <p role="alert" className="alert">
          {problem}
        </p>
      )}
    </div>
  );
}
