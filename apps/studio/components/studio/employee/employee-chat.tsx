"use client";

import { Fragment, useCallback, useEffect, useRef, useState } from "react";
import Link from "next/link";
import { Square } from "lucide-react";
import { toast } from "sonner";
import { errorMessage } from "@/lib/api";
import {
  POLL_EVERY_MS,
  composerLocked,
  getEvents,
  getThread,
  isActiveJob,
  mergeMessages,
  sendMessage,
  stopJob,
  type Job,
  type Msg,
} from "@/lib/assistant";
import {
  CHAT_EMPTY,
  HELPER_CHAT_NOTE,
  HELPER_NEW_CONFIRM,
  HANDOFF_THREAD_NOTE,
  HELPER_THREAD_NOTE,
  OUTSIDE_THREAD_NOTE,
  ROUTINE_THREAD_NOTE,
  canMessage,
  dividerName,
  NEW_CONVERSATION_CONFIRM,
  askedBy,
  getEmployee,
  getHelperThread,
  handoffHref,
  listHelperThreads,
  newConversation,
  newHelperConversation,
  outsideHref,
  runAnchor,
  traceHref,
  whenWords,
  type EmployeeSummary,
  type HelperThreadRow,
  type Routine,
  type RoutineRun,
} from "@/lib/employees";
import { deleteThreadMemories, notifyIfMemoryMessages } from "@/lib/memory";
import { cn } from "@/lib/utils";
import { Button } from "@/components/ui/button";
import { AssistantComposerView } from "@/components/studio/assistant/composer-view";
import { ConfirmDialog } from "@/components/studio/confirm-dialog";
import { MessageView, type RateTarget } from "@/components/studio/assistant/message-view";
import { HandoffTrace, traceSpots } from "@/components/studio/handoff-trace";

/** How often a quiet thread is checked for a new routine run or reply. */
const IDLE_POLL_MS = 15_000;

export interface ThreadEntry {
  /** the thread id; never shown */
  id: string;
  label: string;
  routine: boolean;
  /** an outside task's thread: "From outside · <key name>", shown under its label */
  from?: string;
  /** a collaborator's test conversation (the owner reads it, never writes in it) */
  helper?: boolean;
  /** a collaborator's conversation: when it was last active, or "Ended" */
  sub?: string;
  /** a hand-off's thread: "Asked by <agent>", shown under its label */
  asked?: string;
  /** a hand-off's task (its trace); null when the hand-off is gone */
  rootJobId?: string | null;
}

/** The employee's threads: its chat first, then one per routine (those not yet opened are left
 *  out), then its recent tasks from outside, newest first, then the work other agents asked
 *  for, newest first, then collaborators' test conversations (the owner's view). */
export function threadEntries(
  chatThreadId: string | null,
  routines: Pick<Routine, "name" | "thread_id">[],
  runs: Pick<RoutineRun, "thread_id" | "routine_name" | "outside" | "title" | "handoff">[] = [],
  helpers: HelperThreadRow[] = [],
): ThreadEntry[] {
  const out: ThreadEntry[] = [];
  if (chatThreadId) out.push({ id: chatThreadId, label: "Chat", routine: false });
  for (const r of routines) if (r.thread_id) out.push({ id: r.thread_id, label: r.name, routine: true });
  for (const r of runs)
    if (r.outside && !out.some((e) => e.id === r.thread_id))
      out.push({ id: r.thread_id, label: r.title || "Task", routine: false, from: r.routine_name });
  for (const r of runs)
    if (r.handoff && !r.outside && !out.some((e) => e.id === r.thread_id))
      out.push({ id: r.thread_id, label: r.title || "Task", routine: false, asked: askedBy(r.handoff.from), rootJobId: r.handoff.root_job_id });
  for (const h of helpers)
    if (!out.some((e) => e.id === h.threadId))
      out.push({ id: h.threadId, label: h.helperEmail, routine: false, helper: true, sub: h.archived ? "Ended" : whenWords(h.updatedAt) });
  return out;
}

export function EmployeeThreadList({
  projectId,
  entries,
  current,
}: {
  projectId: string;
  entries: ThreadEntry[];
  current: string | null;
}) {
  const routines = entries.filter((e) => e.routine);
  const outside = entries.filter((e) => e.from);
  const helpers = entries.filter((e) => e.helper);
  const asked = entries.filter((e) => e.asked);
  const href = (e: ThreadEntry) =>
    e.from
      ? outsideHref(projectId, e.id)
      : e.asked
        ? handoffHref(projectId, e.id)
        : e.helper
          ? `/agents/${projectId}?${new URLSearchParams({ thread: e.id, helper: "1" }).toString()}`
          : `/agents/${projectId}?thread=${encodeURIComponent(e.id)}`;
  const link = (e: ThreadEntry) => (
    <Link
      key={e.id}
      href={href(e)}
      aria-current={e.id === current ? "page" : undefined}
      className={cn(
        "block truncate rounded-button px-3 py-2 text-[14px] text-text hover:bg-surface-muted",
        e.id === current && "bg-surface-muted font-medium",
      )}
    >
      {e.label}
      {e.from || e.asked || e.sub ? (
        <span className="block truncate text-[12px] font-normal text-muted">{e.from ?? e.asked ?? e.sub}</span>
      ) : null}
    </Link>
  );
  return (
    <nav aria-label="Threads" className="flex flex-col gap-1">
      {entries.filter((e) => !e.routine && !e.from && !e.asked && !e.helper).map(link)}
      {routines.length ? (
        <>
          <p className="mt-3 px-3 text-[12px] font-medium tracking-wide text-muted uppercase">Routines</p>
          {routines.map(link)}
        </>
      ) : null}
      {outside.length ? (
        <>
          <p className="mt-3 px-3 text-[12px] font-medium tracking-wide text-muted uppercase">From outside</p>
          {outside.map(link)}
        </>
      ) : null}
      {asked.length ? (
        <>
          <p className="mt-3 px-3 text-[12px] font-medium tracking-wide text-muted uppercase">Asked by other agents</p>
          {asked.map(link)}
        </>
      ) : null}
      {helpers.length ? (
        <>
          <p className="mt-3 px-3 text-[12px] font-medium tracking-wide text-muted uppercase">Collaborators&apos; test conversations</p>
          {helpers.map(link)}
        </>
      ) : null}
    </nav>
  );
}

/** A routine run's opening line, drawn as a divider with its name and time. */
export function RoutineDivider({ name, at }: { name: string; at: string }) {
  return (
    <div role="separator" aria-label={`Routine: ${name}`} className="my-2 flex items-center gap-3 text-[13px] text-muted">
      <span className="h-px flex-1 bg-border" />
      <span className="shrink-0">
        <span className="font-medium text-text">Routine: {name}</span>
        {whenWords(at) ? ` · ${whenWords(at)}` : ""}
      </span>
      <span className="h-px flex-1 bg-border" />
    </div>
  );
}

/** Where a thread's answers are rated from: the employee's chat, or a routine's thread. */
export const threadOrigin = (isChat: boolean): RateTarget["from"] => (isChat ? "chat" : "routine");

/** A thread's messages: each routine run under its divider, then its plan, progress, approvals and
 *  result, with thumbs under each finished job's final answer. `ownerApproves`: a collaborator's
 *  view, where approval cards show their own words (only the owner opens an approval).
 *  `traces`: the owner's chat, routine or outside thread, where each job's hand-offs (its trace,
 *  nothing without any) follow its last message; `job` is the thread's current job. */
export function EmployeeMessages({
  messages,
  highlight,
  rate,
  ownerApproves = false,
  traces,
}: {
  messages: Msg[];
  highlight?: string | null;
  rate?: RateTarget;
  ownerApproves?: boolean;
  traces?: { job: Job | null };
}) {
  const spots = traces ? traceSpots(messages, [traces.job?.id]) : null;
  const trace = (id: string) => (
    <HandoffTrace key={`trace-${id}`} jobId={id} running={traces?.job?.id === id && isActiveJob(traces.job)} />
  );
  return (
    <>
      {messages.map((m) => {
        const name = dividerName(m);
        const after = spots?.after.get(m.id);
        return (
          <Fragment key={m.id}>
            <div
              data-msg={m.id}
              className={cn(highlight === m.id && "rounded-card ring-2 ring-primary/40 ring-offset-4 ring-offset-background")}
            >
              {name !== null ? <RoutineDivider name={name} at={m.created_at} /> : <MessageView msg={m} all={messages} rate={rate} ownerApproves={ownerApproves} />}
            </div>
            {after?.map(trace)}
          </Fragment>
        );
      })}
      {spots?.trailing.map(trace)}
    </>
  );
}

/** Below a routine's thread: no composer (only the chat takes messages), but Stop for a running run. */
export function RoutineThreadFooter({
  job,
  onStop,
  note = ROUTINE_THREAD_NOTE,
}: {
  job: Job | null;
  onStop: () => void;
  note?: string;
}) {
  return (
    <div className="flex items-center justify-between gap-3 rounded-card border border-border bg-surface px-4 py-3">
      <p className="text-[14px] text-muted">{note}</p>
      {isActiveJob(job) ? (
        <Button type="button" variant="secondary" onClick={onStop}>
          <Square aria-hidden="true" /> Stop
        </Button>
      ) : null}
    </div>
  );
}

/** Below a hand-off's thread: read-only (the asking agent got the answer), with a link to the
 *  hand-offs of the task it belongs to (none when that hand-off is gone), and Stop for a run. */
export function HandoffThreadBar({
  projectId,
  rootJobId,
  threadId = null,
  job = null,
  onStop = () => {},
}: {
  projectId: string;
  rootJobId: string | null | undefined;
  /** the hand-off's thread: the trace opens over it, so Close returns here */
  threadId?: string | null;
  job?: Job | null;
  onStop?: () => void;
}) {
  return (
    <div className="flex flex-wrap items-center justify-between gap-3 rounded-card border border-border bg-surface px-4 py-3">
      <p className="min-w-0 flex-1 text-[14px] text-muted">{HANDOFF_THREAD_NOTE}</p>
      <div className="flex items-center gap-2">
        {rootJobId ? (
          <Button variant="secondary" size="sm" asChild>
            <Link href={traceHref(projectId, rootJobId, threadId)}>Hand-offs</Link>
          </Button>
        ) : null}
        {isActiveJob(job) ? (
          <Button type="button" variant="secondary" onClick={onStop}>
            <Square aria-hidden="true" /> Stop
          </Button>
        ) : null}
      </div>
    </div>
  );
}

/** Where a trace opened from a link closes to: the thread it was opened over, else the chat. */
export function traceCloseHref(projectId: string, thread: string | null, handoff: boolean): string {
  if (!thread) return `/agents/${projectId}`;
  return handoff ? handoffHref(projectId, thread) : `/agents/${projectId}?thread=${encodeURIComponent(thread)}`;
}

/** A collaborator's view of a shared AI employee: their own test conversation, with New
 *  conversation. Nothing here is remembered, and approvals wait for the owner. */
export function HelperChatFrame({ projectId, threadId, onNew }: { projectId: string; threadId: string; onNew: () => void }) {
  return (
    <div className="flex min-w-0 flex-1 flex-col gap-3">
      <div className="flex flex-wrap items-center justify-between gap-2">
        <p className="min-w-0 flex-1 text-[13px] text-muted">{HELPER_CHAT_NOTE}</p>
        <Button variant="secondary" size="sm" onClick={onNew}>
          New conversation
        </Button>
      </div>
      <ThreadView key={threadId} projectId={projectId} threadId={threadId} isChat at={null} outside={false} ownerApproves />
    </div>
  );
}

/** Loads the collaborator's own conversation (made on first open) and starts new ones. */
function HelperChat({ projectId }: { projectId: string }) {
  const [threadId, setThreadId] = useState<string | null>(null);
  const [error, setError] = useState<string | null>(null);
  const [asking, setAsking] = useState(false);

  useEffect(() => {
    let live = true;
    getHelperThread(projectId).then(
      (t) => live && setThreadId(t.threadId ?? t.id),
      (e) => live && setError(errorMessage(e, "Your conversation couldn't load.")),
    );
    return () => {
      live = false;
    };
  }, [projectId]);

  return (
    <div className="flex w-full gap-6">
      {error ? (
        <p role="alert" className="text-[15px] text-danger">
          {error}
        </p>
      ) : threadId ? (
        <HelperChatFrame projectId={projectId} threadId={threadId} onNew={() => setAsking(true)} />
      ) : (
        <p role="status" className="text-[15px] text-muted">
          Loading your conversation…
        </p>
      )}
      <ConfirmDialog
        open={asking}
        onOpenChange={setAsking}
        title="New conversation"
        description={HELPER_NEW_CONFIRM}
        confirmLabel="Start new conversation"
        onConfirm={async () => {
          try {
            setThreadId(await newHelperConversation(projectId));
          } catch (e) {
            // the API's sentence (for example, a job is still running) is the message
            toast(errorMessage(e));
          }
          setAsking(false);
        }}
      />
    </div>
  );
}

/**
 * The employee's chat (its default view): the chat thread plus one thread per routine in a
 * side list, like the Assistant's. `thread` and `at` come from the address (a run's link).
 * A collaborator gets their own test conversation instead (helper mode).
 */
export function EmployeeChat({
  projectId,
  employee,
  thread,
  at,
  outside = false,
  handoff = false,
  trace = null,
  collaborator = false,
}: {
  projectId: string;
  employee: EmployeeSummary;
  thread: string | null;
  at: string | null;
  /** a task's job whose hand-offs (its trace) open above the thread (owner only) */
  trace?: string | null;
  /** the thread is an outside task's (not in the side list): open it as named */
  outside?: boolean;
  /** the thread is a hand-off's (another agent asked): open it read-only */
  handoff?: boolean;
  /** the reader is a collaborator: helper mode */
  collaborator?: boolean;
}) {
  if (collaborator) return <HelperChat projectId={projectId} />;
  return (
    <OwnerChat projectId={projectId} employee={employee} thread={thread} at={at} outside={outside} handoff={handoff} trace={trace} />
  );
}

function OwnerChat({
  projectId,
  employee,
  thread,
  at,
  outside,
  handoff,
  trace,
}: {
  projectId: string;
  employee: EmployeeSummary;
  thread: string | null;
  at: string | null;
  outside: boolean;
  handoff: boolean;
  trace: string | null;
}) {
  const [routines, setRoutines] = useState<Routine[] | null>(null);
  const [runs, setRuns] = useState<RoutineRun[]>([]);
  const [helpers, setHelpers] = useState<HelperThreadRow[] | null>(null);
  // A new conversation replaces the chat thread until the employee list next loads.
  const [freshChat, setFreshChat] = useState<string | null>(null);
  const [asking, setAsking] = useState<"new" | "forget" | null>(null);
  const chatThreadId = freshChat ?? employee.chat_thread_id;
  const entries = threadEntries(chatThreadId, routines ?? [], runs, helpers ?? []);
  // A run's link names its thread; once the routines are known, an unknown one opens the chat.
  const known = !thread || outside || handoff || routines === null || helpers === null || entries.some((e) => e.id === thread);
  const current = thread && known ? thread : chatThreadId;
  const isChat = canMessage(current, chatThreadId);
  const helperThread = !!current && entries.some((e) => e.id === current && e.helper);
  const askedEntry = current ? entries.find((e) => e.id === current && e.asked) : undefined;
  // a hand-off's thread: read-only; its task's trace once the runs say which it is
  const handoffThread = !isChat && (!!askedEntry || (handoff && current === thread));

  useEffect(() => {
    let live = true;
    getEmployee(employee.id).then(
      (d) => {
        if (!live) return;
        setRoutines(d.routines);
        setRuns(d.runs ?? []);
      },
      () => {},
    );
    // collaborators' test conversations: read-only here (an empty list when it can't be read)
    listHelperThreads(projectId).then(
      (h) => live && setHelpers(h),
      () => live && setHelpers([]),
    );
    return () => {
      live = false;
    };
  }, [employee.id, projectId]);

  return (
    <div className="flex w-full gap-6">
      <aside className="hidden w-52 shrink-0 md:block">
        <EmployeeThreadList projectId={projectId} entries={entries} current={current} />
      </aside>
      <div className="flex min-w-0 flex-1 flex-col gap-3">
        <div className="md:hidden">
          <EmployeeThreadList projectId={projectId} entries={entries} current={current} />
        </div>
        {trace ? <HandoffTrace key={trace} jobId={trace} closeHref={traceCloseHref(projectId, thread, handoff)} /> : null}
        {isChat && current ? (
          <div className="flex flex-wrap items-center justify-end gap-2">
            <Button variant="tertiary" size="sm" onClick={() => setAsking("forget")}>
              Forget what this chat taught
            </Button>
            <Button variant="secondary" size="sm" onClick={() => setAsking("new")}>
              New conversation
            </Button>
          </div>
        ) : null}
        {current ? (
          <ThreadView
            key={current}
            projectId={projectId}
            threadId={current}
            isChat={isChat}
            at={at}
            outside={outside}
            note={helperThread ? HELPER_THREAD_NOTE : undefined}
            handoff={handoffThread ? { rootJobId: askedEntry?.rootJobId ?? null } : undefined}
          />
        ) : (
          <p className="text-[15px] text-muted">{CHAT_EMPTY}</p>
        )}
      </div>
      <ConfirmDialog
        open={asking === "new"}
        onOpenChange={(o) => !o && setAsking(null)}
        title="New conversation"
        description={NEW_CONVERSATION_CONFIRM}
        confirmLabel="Start new conversation"
        onConfirm={async () => {
          try {
            setFreshChat(await newConversation(employee.id));
            setAsking(null);
          } catch (e) {
            // the API's sentence (for example, a job is still running) is the message
            toast(errorMessage(e));
            setAsking(null);
          }
        }}
      />
      <ConfirmDialog
        open={asking === "forget"}
        onOpenChange={(o) => !o && setAsking(null)}
        title="Delete what this chat taught"
        description="Memories Zerolag saved from this chat will be deleted."
        confirmLabel="Delete"
        destructive
        onConfirm={async () => {
          if (!current) return;
          try {
            const r = await deleteThreadMemories(current);
            toast(r.deleted === 1 ? "Deleted 1 memory." : `Deleted ${r.deleted} memories.`);
          } catch (e) {
            toast(errorMessage(e));
          }
        }}
      />
    </div>
  );
}

/** One thread of an AI employee: its messages, polled, with the composer on the chat thread. */
export function ThreadView({
  projectId,
  threadId,
  isChat,
  at,
  outside,
  note,
  handoff,
  ownerApproves = false,
  shared = false,
}: {
  projectId: string;
  threadId: string;
  isChat: boolean;
  at: string | null;
  outside: boolean;
  /** a hand-off's thread: read-only, with its task's trace when known */
  handoff?: { rootJobId: string | null };
  /** a read-only thread's note in place of the composer (a collaborator's conversation) */
  note?: string;
  /** a collaborator's own conversation: approvals show their own words */
  ownerApproves?: boolean;
  /** the person's own thread with an AI employee shared with them (rated on their own route) */
  shared?: boolean;
}) {
  const [messages, setMessages] = useState<Msg[]>([]);
  const [job, setJob] = useState<Job | null>(null);
  const [error, setError] = useState<string | null>(null);
  const [loaded, setLoaded] = useState(false);
  const [highlight, setHighlight] = useState<string | null>(null);
  const last = useRef<string | undefined>(undefined);
  const list = useRef<HTMLDivElement>(null);
  const bottom = useRef<HTMLDivElement>(null);
  const anchored = useRef(false);

  useEffect(() => {
    let live = true;
    getThread(threadId).then(
      (t) => {
        if (!live) return;
        setMessages(t.messages);
        setJob(t.job);
        last.current = t.messages[t.messages.length - 1]?.id;
        setLoaded(true);
      },
      (e) => {
        if (!live) return;
        setError(errorMessage(e, "That thread couldn't load."));
        setLoaded(true);
      },
    );
    return () => {
      live = false;
    };
  }, [threadId]);

  const poll = useCallback(() => {
    getEvents(threadId, last.current).then(
      (ev) => {
        notifyIfMemoryMessages(ev.messages);
        setMessages((m) => {
          const next = mergeMessages(m, ev.messages);
          last.current = next[next.length - 1]?.id;
          return next;
        });
        setJob(ev.job);
      },
      () => {},
    );
  }, [threadId]);

  const active = isActiveJob(job);
  useEffect(() => {
    if (!loaded) return;
    const t = window.setInterval(poll, active ? POLL_EVERY_MS : IDLE_POLL_MS);
    return () => window.clearInterval(t);
  }, [loaded, active, poll]);

  // A run's link opens its thread at that run; otherwise the newest message is in view.
  useEffect(() => {
    if (!loaded) return;
    if (at && !anchored.current) {
      anchored.current = true;
      const id = runAnchor(messages, at);
      const el = id ? list.current?.querySelector<HTMLElement>(`[data-msg="${CSS.escape(id)}"]`) : null;
      if (el) {
        setHighlight(id);
        el.scrollIntoView?.({ block: "start" });
        return;
      }
    }
    if (!at || anchored.current) bottom.current?.scrollIntoView?.({ block: "end" });
    // only on load and when messages arrive
  }, [loaded, messages.length]); // eslint-disable-line react-hooks/exhaustive-deps

  async function send(text: string) {
    try {
      const r = await sendMessage(threadId, text);
      const mine: Msg = {
        id: `local-${Date.now()}`,
        role: "user",
        kind: "text",
        body: { text },
        created_at: new Date().toISOString(),
      };
      setMessages((m) => [...m, mine]);
      setJob({ id: r.job_id, status: "running" });
    } catch (e) {
      toast(errorMessage(e, "Couldn't send that — try again."));
    }
  }
  async function stop() {
    if (!job) return;
    try {
      await stopJob(job.id);
      setJob({ ...job, status: "stopped" });
    } catch (e) {
      toast(errorMessage(e, "Couldn't stop that — try again."));
    }
  }

  return (
    <section
      aria-label={isChat ? "Chat" : handoff ? "Asked by another agent" : note ? "Test conversation" : "Routine runs"}
      className="flex min-w-0 flex-1 flex-col gap-4"
    >
      <div ref={list} className="flex flex-col gap-3">
        {error ? (
          <p role="alert" className="text-[15px] text-danger">
            {error}
          </p>
        ) : null}
        {loaded && messages.length === 0 && !error ? (
          <p className="py-10 text-center text-[15px] text-muted">
            {ownerApproves
              ? "Ask this AI employee to do something to test it."
              : isChat
                ? CHAT_EMPTY
                : note || handoff || shared
                  ? "Nothing here yet."
                  : "This routine hasn't run yet. Use Run now on the Routines tab to try it."}
          </p>
        ) : null}
        <EmployeeMessages
          messages={messages}
          highlight={highlight}
          rate={{ projectId, from: threadOrigin(isChat), job, shared }}
          ownerApproves={ownerApproves}
          traces={handoff || note || ownerApproves || shared ? undefined : { job }}
        />
        {job?.status === "error" ? (
          <p role="alert" className="text-[15px] text-danger">
            {job.error || "That didn't work."}
          </p>
        ) : null}
        {job?.status === "stopped" ? <p className="text-[13px] text-muted">Stopped.</p> : null}
        <div ref={bottom} />
      </div>
      <div className="sticky bottom-0 bg-background pb-2">
        {handoff ? (
          <HandoffThreadBar projectId={projectId} rootJobId={handoff.rootJobId} threadId={threadId} job={job} onStop={() => void stop()} />
        ) : isChat ? (
          <AssistantComposerView
            locked={composerLocked(job)}
            placeholder="Ask this agent to do something…"
            onSend={(t) => void send(t)}
            onStop={() => void stop()}
          />
        ) : (
          <RoutineThreadFooter job={job} onStop={() => void stop()} note={outside ? OUTSIDE_THREAD_NOTE : note} />
        )}
      </div>
    </section>
  );
}
