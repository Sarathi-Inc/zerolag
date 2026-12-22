"use client";

import { useCallback, useEffect, useId, useRef, useState, type ReactNode } from "react";
import Link from "next/link";
import { FlaskConical, Hourglass, LoaderCircle, Power, RotateCcw } from "lucide-react";
import { ApiError, errorMessage } from "@/lib/api";
import {
  endPreview,
  getPreview,
  getPreviewRun,
  isSessionGone,
  jsonOutput,
  runPreview,
  runTokens,
  sendPreviewMessage,
  startPreview,
  startPreviewConversation,
  clearPreviewMemory,
  type AgentTemplate,
  type PreviewReply,
  type PreviewRun,
  type ProjectAgent,
  SHARED_TRY_BANNER,
} from "@/lib/data";
import { cn } from "@/lib/utils";
import { Button } from "@/components/ui/button";
import { Textarea } from "@/components/ui/textarea";
import { Composer } from "./composer";
import { Markdown } from "./markdown";
import { Message } from "./message";
import { StatusChip } from "./status-chip";
import { RateRun } from "./rate-run";
import { TestResults } from "./project-overview";
import { TaskTest } from "./task-test";
import { AgentApprovals } from "./approvals/agent-approvals";

const ENDED = "Your test session ended — start again.";

type Phase = "loading" | "idle" | "starting" | "running";

/** The Try tab of an agent Zerolag built: a private session with the real agent, beside its test cases. */
export function ProjectTest({ project }: { project: ProjectAgent }) {
  const { draft, build } = project;
  if (draft.status !== "ready" || build?.status !== "ready") return <NotReady project={project} />;
  const name = draft.prd?.name ?? draft.title;
  const template = draft.prd?.template ?? "chat";
  return (
    <div className="grid grid-cols-1 gap-10 xl:grid-cols-[minmax(0,3fr)_minmax(0,2fr)]">
      {template === "task" ? (
        <TaskTest projectId={draft.id} name={name} plan={draft.prd?.task} />
      ) : (
        <Session projectId={draft.id} name={name} template={template} hasMemory={!!draft.prd?.memory} />
      )}
      <section aria-labelledby="test-cases-h" className="min-w-0">
        <div className="flex items-center justify-between gap-3">
          <h2 id="test-cases-h" className="text-xl font-semibold text-text">
            Test cases
          </h2>
          <Link
            href={`/agents/new/${draft.id}`}
            className="text-[13px] font-medium text-primary-ink hover:underline focus-visible:ring-2 focus-visible:ring-primary focus-visible:outline-none"
          >
            View build
          </Link>
        </div>
        <p className="mt-1 text-[13px] text-muted">Results from the latest build.</p>
        <div className="mt-4 rounded-card border border-border bg-surface p-5">
          <TestResults project={project} />
        </div>
      </section>
    </div>
  );
}

function NotReady({ project }: { project: ProjectAgent }) {
  const building = project.draft.status === "building" || project.build?.status === "building";
  return (
    <section
      aria-labelledby="not-ready-h"
      className="mx-auto flex w-full max-w-2xl flex-col items-center rounded-card border border-border bg-surface px-6 py-12 text-center"
    >
      <span className="flex size-12 items-center justify-center rounded-card bg-primary-soft text-primary">
        <Hourglass className="size-6" aria-hidden="true" />
      </span>
      <p className="mt-4 text-[13px] font-medium tracking-wide text-muted uppercase">Try</p>
      <h2 id="not-ready-h" className="mt-1 text-xl font-semibold text-text">
        Your agent isn&apos;t ready to test yet
      </h2>
      <p className="mt-1 max-w-sm text-[15px] text-muted">
        {building
          ? "Zerolag is still building it. Once its test cases pass, you can talk to it here."
          : "Its last build didn't pass. Once a build passes, you can talk to it here."}
      </p>
      <Button asChild variant="secondary" className="mt-6">
        <Link href={`/agents/new/${project.draft.id}`}>See the build</Link>
      </Button>
    </section>
  );
}

/** Starts, shows and ends the person's own preview session; the playground lives inside it.
 *  `shared`: someone the agent is shared with for use tries it (their own session, on their
 *  account), with no approvals or ratings: those are the owner's. */
export function Session({
  projectId,
  name,
  template,
  hasMemory,
  shared = false,
}: {
  projectId: string;
  name: string;
  template: AgentTemplate;
  hasMemory: boolean;
  shared?: boolean;
}) {
  const [phase, setPhase] = useState<Phase>("loading");
  const [expiresAt, setExpiresAt] = useState<string | null>(null);
  const [ended, setEnded] = useState(false);
  const [error, setError] = useState<string | null>(null);
  const [ending, setEnding] = useState(false);
  // a new session gets a fresh playground
  const [session, setSession] = useState(0);

  const start = useCallback(async () => {
    setPhase("starting");
    setError(null);
    try {
      const s = await startPreview(projectId);
      setExpiresAt(s.expiresAt);
      setEnded(false);
      setSession((n) => n + 1);
      setPhase("running");
    } catch (e) {
      setError(errorMessage(e, "Your agent didn't start — try again."));
      setPhase("idle");
    }
  }, [projectId]);

  const gone = useCallback(() => {
    setPhase("idle");
    setExpiresAt(null);
    setEnded(true);
  }, []);

  // A reload picks up the session that is running (or still starting).
  useEffect(() => {
    let live = true;
    getPreview(projectId).then(
      (s) => {
        if (!live) return;
        if (s.status === "running") {
          setExpiresAt(s.expiresAt);
          setPhase("running");
        } else if (s.status === "starting") {
          void start(); // joins the start in flight
        } else {
          setPhase("idle");
        }
      },
      () => live && setPhase("idle"),
    );
    return () => {
      live = false;
    };
  }, [projectId, start]);

  // Sessions are capped at 15 minutes: say so when the time is up.
  useEffect(() => {
    if (phase !== "running" || !expiresAt) return;
    const ms = new Date(expiresAt).getTime() - Date.now();
    const t = window.setTimeout(gone, Math.max(0, ms));
    return () => window.clearTimeout(t);
  }, [phase, expiresAt, gone]);

  async function end() {
    setEnding(true);
    setError(null); // a stale error never sits beside a fresh attempt
    try {
      await endPreview(projectId);
      setEnded(false);
      setExpiresAt(null);
      setPhase("idle");
    } catch (e) {
      setError(errorMessage(e, "Couldn't end the session — try again."));
    } finally {
      setEnding(false);
    }
  }

  return (
    <section aria-labelledby="try-h" className="flex min-w-0 flex-col">
      <h2 id="try-h" className="text-xl font-semibold text-text">
        {shared ? `Try ${name}` : "Try your agent"}
      </h2>
      <p className="mt-1 text-[13px] text-muted">
        {shared ? SHARED_TRY_BANNER : "A private session with the agent Zerolag built. Nothing here reaches your customers."}
      </p>
      <div className="mt-4 flex flex-1 flex-col">
        {phase === "loading" ? (
          <Panel>
            <p role="status" className="text-[15px] text-muted">
              Checking for a test session…
            </p>
          </Panel>
        ) : phase === "starting" ? (
          <Panel>
            <div role="status" className="flex flex-col items-center gap-3">
              <LoaderCircle className="size-6 text-primary motion-safe:animate-spin" aria-hidden="true" />
              <p className="text-[15px] font-medium text-text">Starting your agent…</p>
              <p className="max-w-xs text-[13px] text-muted">The first start can take a minute while Zerolag packages it.</p>
            </div>
          </Panel>
        ) : phase === "idle" ? (
          <Panel>
            <span className="flex size-12 items-center justify-center rounded-card bg-primary-soft text-primary">
              <FlaskConical className="size-6" aria-hidden="true" />
            </span>
            {ended ? (
              <p role="status" className="mt-4 text-[15px] font-medium text-text">
                {ENDED}
              </p>
            ) : (
              <p className="mt-4 text-[15px] font-medium text-text">
                {shared ? `Talk to ${name}` : `Talk to ${name} before you deploy it`}
              </p>
            )}
            <p className="mt-1 max-w-sm text-[13px] text-muted">
              {`Zerolag starts a private copy of ${shared ? "this" : "your"} agent to ${template === "chat" ? "chat with" : "send inputs to"}.`}{" "}
              A session lasts up to 15 minutes.
            </p>
            {error ? (
              <p role="alert" className="mt-3 max-w-sm text-[13px] text-danger">
                {error}
              </p>
            ) : null}
            <Button className="mt-6" onClick={start}>
              {ended ? "Start again" : "Start a test session"}
            </Button>
          </Panel>
        ) : (
          <>
            <div className="flex flex-wrap items-center justify-between gap-x-3 gap-y-1 rounded-card border border-border bg-primary-soft px-4 py-2">
              <p className="min-w-0 text-[13px] text-text">
                Private test session{expiresAt ? ` · ends at ${clock(expiresAt)}` : ""}
              </p>
              <Button variant="tertiary" size="sm" onClick={end} disabled={ending} className="shrink-0">
                <Power aria-hidden="true" /> {ending ? "Ending…" : "End session"}
              </Button>
            </div>
            {error ? (
              <p role="alert" className="mt-2 text-[13px] text-danger">
                {error}
              </p>
            ) : null}
            {shared ? null : <AgentApprovals agentId={projectId} />}
            {template === "chat" ? (
              <ChatPlayground key={session} projectId={projectId} name={name} hasMemory={hasMemory} rate={!shared} onGone={gone} />
            ) : (
              <IoPlayground key={session} projectId={projectId} rate={!shared} onGone={gone} />
            )}
          </>
        )}
      </div>
    </section>
  );
}

function Panel({ children }: { children: ReactNode }) {
  return (
    <div className="flex min-h-[320px] flex-col items-center justify-center rounded-card border border-border bg-surface px-6 py-12 text-center">
      {children}
    </div>
  );
}

const clock = (iso: string) => new Date(iso).toLocaleTimeString([], { hour: "numeric", minute: "2-digit" });

function seconds(ms: number) {
  return ms < 1000 ? `${ms} ms` : `${(ms / 1000).toFixed(1)} s`;
}

/** "1.2 s · 15 tokens" for a run whose details came back. */
function RunFacts({ run, className }: { run: PreviewRun; className?: string }) {
  const tokens = runTokens(run);
  return (
    <ul aria-label="Run details" className={cn("flex flex-wrap items-center gap-x-3 gap-y-1 text-xs text-muted", className)}>
      {run.latency_ms != null ? (
        <li>
          <span className="sr-only">Took </span>
          {seconds(run.latency_ms)}
        </li>
      ) : null}
      {tokens != null ? <li>{tokens.toLocaleString()} tokens</li> : null}
    </ul>
  );
}

/** A run's details, or null when they couldn't be read (the reply itself still shows). */
async function details(projectId: string, runId: string): Promise<PreviewRun | null> {
  try {
    return await getPreviewRun(projectId, runId);
  } catch {
    return null;
  }
}

interface Turn {
  id: string;
  question: string;
  reply?: PreviewReply;
  run?: PreviewRun | null;
  /** why the message didn't get a reply */
  error?: string;
}

/** The Try tab chats as the user "preview" when the agent has memory; this forgets what it learned. */
export function PreviewUserLine({
  projectId,
  onCleared,
  onGone,
}: {
  projectId: string;
  onCleared: () => void;
  onGone?: () => void;
}) {
  const [busy, setBusy] = useState(false);
  const [note, setNote] = useState<string | null>(null);
  async function clear() {
    setBusy(true);
    setNote(null);
    try {
      await clearPreviewMemory(projectId);
      onCleared();
      setNote("Memory cleared.");
    } catch (e) {
      if (isSessionGone(e) && onGone) return onGone();
      setNote(errorMessage(e, "Couldn't clear the memory — try again."));
    } finally {
      setBusy(false);
    }
  }
  return (
    <div className="flex flex-wrap items-center gap-x-3 gap-y-1 text-[13px] text-muted">
      <span>Testing as user “preview”.</span>
      <Button variant="tertiary" size="sm" onClick={clear} disabled={busy}>
        Clear memory
      </Button>
      {note ? <span role="status">{note}</span> : null}
    </div>
  );
}

function ChatPlayground({
  projectId,
  name,
  hasMemory,
  rate,
  onGone,
}: {
  projectId: string;
  name: string;
  hasMemory: boolean;
  /** offer a rating on each answer (not for someone the agent is shared with for use) */
  rate: boolean;
  onGone: () => void;
}) {
  const [turns, setTurns] = useState<Turn[]>([]);
  const conversation = useRef<string | null>(null);
  const counter = useRef(0);
  const busy = turns.some((t) => !t.reply && !t.error);
  const patch = (id: string, p: Partial<Turn>) => setTurns((ts) => ts.map((t) => (t.id === id ? { ...t, ...p } : t)));

  async function send(text: string) {
    const id = `t${++counter.current}`;
    setTurns((ts) => [...ts, { id, question: text }]);
    try {
      let reply: PreviewReply;
      try {
        conversation.current ??= await startPreviewConversation(projectId);
        reply = await sendPreviewMessage(projectId, conversation.current, text);
      } catch (e) {
        // the agent restarted (e.g. after a rebuild) and lost the conversation: start a new one
        if (!(e instanceof ApiError && e.status === 404)) throw e;
        conversation.current = await startPreviewConversation(projectId);
        reply = await sendPreviewMessage(projectId, conversation.current, text);
      }
      patch(id, { reply });
      patch(id, { run: await details(projectId, reply.run_id) });
    } catch (e) {
      if (isSessionGone(e)) return onGone();
      patch(id, { error: errorMessage(e, "The agent didn't answer — try again.") });
    }
  }

  function reset() {
    conversation.current = null;
    setTurns([]);
  }

  return (
    <div className="flex min-h-[320px] flex-1 flex-col md:min-h-[420px]">
      <div role="log" aria-label="Test conversation" aria-live="polite" className="flex flex-1 flex-col gap-6 py-6">
        {turns.length === 0 ? (
          <p className="m-auto max-w-sm text-center text-[15px] text-muted">
            Ask {name} something to see how it answers.
          </p>
        ) : null}
        {turns.map((t) => (
          <div key={t.id} className="flex flex-col gap-6">
            <Message role="user">{t.question}</Message>
            <Message role="assistant">
              {t.error ? (
                <p className="text-danger">{t.error}</p>
              ) : !t.reply ? (
                <p className="text-muted" role="status">
                  Thinking…
                </p>
              ) : t.reply.status === "failed" ? (
                <p className="text-danger">
                  The agent couldn&apos;t answer: {t.reply.error ?? "something went wrong."}
                </p>
              ) : (
                <Markdown text={t.reply.output ?? ""} />
              )}
              {t.run ? <RunFacts run={t.run} /> : null}
              {rate && t.reply?.status === "succeeded" ? (
                <RateRun projectId={projectId} runId={t.reply.run_id} from="test" />
              ) : null}
            </Message>
          </div>
        ))}
      </div>
      <div className="sticky bottom-0 -mx-1 flex flex-col gap-2 bg-background px-1 pt-2 pb-4">
        <div>
          <Button variant="tertiary" size="sm" onClick={reset} disabled={turns.length === 0 || busy}>
            <RotateCcw aria-hidden="true" /> New conversation
          </Button>
        </div>
        <Composer variant="inline" placeholder={`Message ${name}…`} busy={busy} onSubmit={send} autoFocus />
        {hasMemory ? <PreviewUserLine projectId={projectId} onCleared={reset} onGone={onGone} /> : null}
      </div>
    </div>
  );
}

function IoPlayground({ projectId, rate, onGone }: { projectId: string; rate: boolean; onGone: () => void }) {
  const [input, setInput] = useState("");
  const [busy, setBusy] = useState(false);
  const [reply, setReply] = useState<PreviewReply | null>(null);
  const [run, setRun] = useState<PreviewRun | null>(null);
  const [error, setError] = useState<string | null>(null);
  const inputId = useId();
  const canRun = !busy && input.trim().length > 0;

  async function submit() {
    if (!canRun) return;
    setBusy(true);
    setError(null);
    try {
      const r = await runPreview(projectId, input.trim());
      setReply(r);
      setRun(await details(projectId, r.run_id));
    } catch (e) {
      if (isSessionGone(e)) return onGone();
      setError(errorMessage(e, "The agent didn't answer — try again."));
    } finally {
      setBusy(false);
    }
  }

  const json = reply ? jsonOutput(reply.output) : null;
  return (
    <div className="mt-4 flex flex-col gap-4">
      <form
        className="flex flex-col gap-2"
        onSubmit={(e) => {
          e.preventDefault();
          void submit();
        }}
      >
        <label htmlFor={inputId} className="text-[13px] font-medium text-text">
          Input
        </label>
        <Textarea
          id={inputId}
          value={input}
          onChange={(e) => setInput(e.target.value)}
          onKeyDown={(e) => {
            if (e.key === "Enter" && (e.metaKey || e.ctrlKey)) {
              e.preventDefault();
              void submit();
            }
          }}
          placeholder="Paste or type what the agent should work on…"
          className="min-h-28"
          autoFocus
        />
        <div className="flex items-center justify-between gap-3">
          <p className="text-xs text-muted">⌘/Ctrl + Enter to run</p>
          <Button type="submit" disabled={!canRun}>
            {busy ? (
              <>
                <LoaderCircle className="motion-safe:animate-spin" aria-hidden="true" /> Running…
              </>
            ) : (
              "Run"
            )}
          </Button>
        </div>
      </form>

      <section aria-labelledby="output-h" className="rounded-card border border-border bg-surface p-5">
        <div className="flex flex-wrap items-center justify-between gap-2">
          <h3 id="output-h" className="text-[15px] font-semibold text-text">
            Output
          </h3>
          {reply && !busy ? (
            <span role="status">
              <StatusChip
                status={reply.status === "succeeded" ? "completed" : "failed"}
                label={reply.status === "succeeded" ? "Succeeded" : "Failed"}
              />
            </span>
          ) : null}
        </div>
        <div className="mt-3">
          {busy ? (
            <p role="status" className="text-[15px] text-muted">
              Thinking…
            </p>
          ) : error ? (
            <p role="alert" className="text-[15px] text-danger">
              {error}
            </p>
          ) : !reply ? (
            <p className="text-[15px] text-muted">Run an input to see the agent&apos;s output here.</p>
          ) : (
            <div className="flex flex-col gap-3">
              {reply.status === "failed" ? (
                <p className="text-[15px] text-danger">{reply.error ?? "The run failed."}</p>
              ) : null}
              {json !== null ? (
                <pre
                  tabIndex={0}
                  aria-label="JSON output"
                  className="max-h-[420px] overflow-auto rounded-input bg-surface-muted p-4 font-mono text-[13px] leading-relaxed break-words whitespace-pre-wrap text-text"
                >
                  <code>{JSON.stringify(json, null, 2)}</code>
                </pre>
              ) : reply.output ? (
                <Markdown text={reply.output} />
              ) : null}
              {run ? <RunFacts run={run} /> : null}
              {rate && reply.status === "succeeded" ? (
                <RateRun key={reply.run_id} projectId={projectId} runId={reply.run_id} from="test" />
              ) : null}
            </div>
          )}
        </div>
      </section>
    </div>
  );
}
