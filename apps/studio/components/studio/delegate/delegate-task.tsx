"use client";

import { useEffect, useRef, useState } from "react";
import { useRouter } from "next/navigation";
import Link from "next/link";
import { Clock, Plus, Square } from "lucide-react";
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
  str,
  takeJustStarted,
  type Job,
  type Msg,
} from "@/lib/assistant";
import {
  HISTORY_HREF,
  getSteps,
  latestResult,
  liveTotals,
  markSeen,
  planView,
  receipt,
  stepGroups,
  taskBase,
  taskStatus,
  taskTitle,
  usedFrom,
  type StepSummary,
  type TaskStatus,
} from "@/lib/delegate";
import { notifyIfMemoryMessages } from "@/lib/memory";
import { AssistantComposerView } from "@/components/studio/assistant/composer-view";
import { HandoffTrace, traceSpots } from "@/components/studio/handoff-trace";
import { EmployeeCard, MessageView } from "@/components/studio/assistant/message-view";
import { Button, buttonVariants } from "@/components/ui/button";
import { Skeleton } from "@/components/ui/skeleton";
import { TaskAsk } from "./task-ask";
import { TaskPlan } from "./task-plan";
import { TaskQuestion } from "./task-question";
import { TaskRail } from "./task-rail";
import { TaskReceipt } from "./task-receipt";
import { TaskResult } from "./task-result";

const EYEBROW: Record<TaskStatus, string> = {
  idle: "Delegate",
  working: "Delegate · working",
  waiting: "Delegate · waiting for you",
  asking: "Delegate · needs your answer",
  done: "Delegate · done",
  stopped: "Delegate · stopped",
  error: "Delegate · stopped",
};

export interface TaskViewProps {
  messages: Msg[];
  job: Job | null;
  isPrivate: boolean;
  /** "From outside · <token name>" when a personal token started the task: it opens read-only */
  source?: string | null;
  /** the task's spend and working time so far, all its jobs */
  totals: { spent: number; seconds: number };
  /** the clock the rail shows (ticks while a job runs) */
  elapsed: number;
  /** each job's tool steps, by job id */
  steps: Record<string, StepSummary[]>;
  /** the task's thread: "Forget what this task taught" needs it */
  threadId?: string;
  /** the thread's stored title, when no message names the task */
  fallbackTitle?: string;
  /** a question that arrived live (while the page polled): the box takes focus to answer it */
  askedLive?: string | null;
  onSend: (text: string) => void;
  onStop: () => void;
  onNew: () => void;
}

/** One message of the task, in the order it came. */
function TaskMessage({ msg, all, isPrivate }: { msg: Msg; all: Msg[]; isPrivate: boolean }) {
  switch (msg.kind) {
    case "approval":
      return str(msg.body.approval_id) ? <TaskAsk approvalId={str(msg.body.approval_id)} /> : null;
    case "employee":
      return <EmployeeCard msg={msg} title="Make it an AI employee" />;
    case "result":
      return <TaskResult msg={msg} isPrivate={isPrivate} />;
    case "question":
      return <TaskQuestion msg={msg} />;
    case "progress":
      return <p className="px-1 font-mono text-[12.5px] text-ink-3">{str(msg.body.text)}</p>;
    default:
      if (msg.role === "user")
        return (
          <div className="ml-auto max-w-[85%] rounded-card bg-surface-muted px-4 py-2.5 text-[15px] break-words whitespace-pre-wrap text-text">
            {str(msg.body.text)}
          </div>
        );
      return <MessageView msg={msg} all={all} />;
  }
}

/** A task, start to finish: the plan, the conversation, the result and its receipt. */
export function DelegateTaskView({
  messages,
  job,
  isPrivate,
  source = null,
  totals,
  elapsed,
  steps,
  fallbackTitle = "",
  threadId,
  askedLive = null,
  onSend,
  onStop,
  onNew,
}: TaskViewProps) {
  const status = taskStatus(job, false, messages);
  const active = isActiveJob(job);
  const firstUser = messages.find((m) => m.role === "user");
  const plan = planView(messages, job);
  const planSteps = plan?.job_id ? (steps[plan.job_id] ?? []) : [];
  const groups = plan ? stepGroups(messages, planSteps, plan.steps.length) : [];
  const done = receipt(job, { spent_usd: String(totals.spent), seconds: totals.seconds, jobs: 0 }, messages);
  const lastResult = latestResult(messages);
  const used = usedFrom(Object.values(steps).flat());
  const shown = messages.filter((m) => m !== firstUser && m.kind !== "plan");
  // Each job is its own task root: its hand-offs show after its last message, however it ended.
  const spots = traceSpots(shown, [...messages.map((m) => m.job_id), job?.id]);
  const trace = (id: string) => <HandoffTrace key={`trace-${id}`} jobId={id} running={job?.id === id && active} />;

  return (
    <div className="mx-auto w-full max-w-[1160px] pt-6 pb-16 md:pt-10">
      <header className="grid grid-cols-1 items-end gap-6 md:grid-cols-[minmax(0,1fr)_auto]">
        <div className="min-w-0">
          <p className="font-mono text-[12.5px] font-medium text-ink-3">{EYEBROW[status]}</p>
          <h1 className="mt-2.5 max-w-[36ch] text-[22px] leading-[1.2] font-semibold tracking-[-0.035em] break-words text-text md:text-[30px]">
            {taskTitle(messages, fallbackTitle)}
          </h1>
        </div>
        <div className="flex flex-wrap gap-2">
          <Link href={HISTORY_HREF} className={buttonVariants({ variant: "tertiary" })}>
            <Clock aria-hidden="true" /> History
          </Link>
          {active ? (
            <Button variant="secondary" onClick={onStop}>
              <Square aria-hidden="true" /> Stop
            </Button>
          ) : (
            <Button onClick={onNew}>
              <Plus aria-hidden="true" /> New task
            </Button>
          )}
        </div>
      </header>

      <div className="mt-8 grid grid-cols-1 items-start gap-10 min-[1120px]:grid-cols-[minmax(0,1fr)_320px]">
        <div className="flex min-w-0 flex-col gap-[18px]">
          {plan ? <TaskPlan steps={plan.steps} groups={groups} active={active} /> : null}
          {shown.map((m) => (
            <div key={m.id} id={`dg-msg-${m.id}`} className="flex scroll-mt-6 flex-col gap-[18px]">
              <TaskMessage msg={m} all={messages} isPrivate={isPrivate} />
              {done && m === lastResult ? <TaskReceipt receipt={done} /> : null}
              {spots.after.get(m.id)?.map(trace)}
            </div>
          ))}
          {spots.trailing.map(trace)}
          {done && !lastResult ? <TaskReceipt receipt={done} /> : null}
          {job?.status === "stopped" || job?.status === "error" ? (
            <div
              role={job.status === "error" ? "alert" : "status"}
              className="flex flex-col items-start gap-3 rounded-card border border-border bg-surface p-5"
            >
              <p className={job.status === "error" ? "text-[15px] text-danger" : "text-[15px] text-text"}>
                {job.status === "error" ? job.error || "That didn't work." : "Stopped. Nothing else was sent."}
              </p>
              <Button size="sm" onClick={onNew}>
                <Plus aria-hidden="true" /> New task
              </Button>
            </div>
          ) : null}
          {source ? (
            <p role="note" className="px-1 text-[13px] text-muted">
              {source}. This task is read-only here.
            </p>
          ) : (
            <section aria-labelledby="dg-change-h" className="mt-2 flex flex-col gap-2.5">
              <h2 id="dg-change-h" className="px-1 text-[15px] font-bold tracking-[-0.01em] text-text">
                Ask for a change
              </h2>
              <AssistantComposerView
                locked={composerLocked(job)}
                onSend={onSend}
                onStop={onStop}
                placeholder={status === "asking" ? "Answer its question…" : "Ask for a change, or answer its question…"}
                focusKey={status === "asking" ? (askedLive ?? null) : null}
              />
              <p className="px-1 text-[12.5px] text-ink-3">
                Starting a new task clears this page; the receipt stays on Home.
              </p>
            </section>
          )}
        </div>
        <TaskRail
          status={status}
          seconds={elapsed}
          spent={totals.spent}
          used={used}
          isPrivate={isPrivate}
          threadId={threadId}
        />
      </div>
    </div>
  );
}

function Loading() {
  return (
    <div aria-busy="true" className="mx-auto w-full max-w-[1160px] pt-6 md:pt-10">
      <Skeleton className="h-4 w-40" />
      <Skeleton className="mt-3 h-9 w-full max-w-[520px]" />
      <div className="mt-8 grid gap-10 min-[1120px]:grid-cols-[minmax(0,1fr)_320px]">
        <Skeleton className="h-[220px] rounded-card" />
        <Skeleton className="h-[160px] rounded-card" />
      </div>
    </div>
  );
}

/** The task page: loads the thread, polls while a job runs, and keeps the step words fresh. */
export function DelegateTask({ threadId }: { threadId: string }) {
  const router = useRouter();
  const [messages, setMessages] = useState<Msg[]>([]);
  const [job, setJob] = useState<Job | null>(null);
  const [isPrivate, setIsPrivate] = useState(false);
  const [source, setSource] = useState<string | null>(null);
  const [title, setTitle] = useState("");
  const [base, setBase] = useState({ spent: 0, seconds: 0 });
  const [steps, setSteps] = useState<Record<string, StepSummary[]>>({});
  const [loaded, setLoaded] = useState(false);
  const [error, setError] = useState<string | null>(null);
  const [tick, setTick] = useState(0);
  const last = useRef<string | undefined>(undefined);
  const fetched = useRef(new Set<string>());
  const secondsNow = useRef(0);
  // Messages already on the page: only an approval, question or result that arrives later
  // scrolls into view.
  const known = useRef(new Set<string>());
  const [scrollTo, setScrollTo] = useState<string | null>(null);
  // A question that arrived while the page polled (not one already there on load).
  const [askedLive, setAskedLive] = useState<string | null>(null);

  useEffect(() => {
    let live = true;
    getThread(threadId).then(
      (t) => {
        if (!live) return;
        known.current = new Set(t.messages.map((m) => m.id));
        // A task just started here: a question already waiting arrived live, so it takes focus.
        if (takeJustStarted(threadId)) {
          const asked = t.messages.filter((m) => m.kind === "question").at(-1);
          if (asked) setAskedLive(asked.id);
        }
        setMessages(t.messages);
        setJob(t.job);
        setIsPrivate(!!t.private);
        setSource(t.outside ? t.source || "From outside" : null);
        setTitle(t.title);
        setBase(taskBase({ spent_usd: t.spent_usd ?? "0", seconds: t.seconds ?? 0, jobs: t.jobs ?? 0 }, t.job));
        last.current = t.messages[t.messages.length - 1]?.id;
        setLoaded(true);
      },
      (e) => {
        if (!live) return;
        setError(errorMessage(e, "That task couldn't load."));
        setLoaded(true);
      },
    );
    return () => {
      live = false;
    };
  }, [threadId]);

  const active = isActiveJob(job);
  useEffect(() => {
    if (!active) return;
    const t = window.setInterval(() => {
      getEvents(threadId, last.current).then(
        (ev) => {
          notifyIfMemoryMessages(ev.messages);
          const fresh = ev.messages.filter(
            (m) => !known.current.has(m.id) && (m.kind === "approval" || m.kind === "question" || m.kind === "result"),
          );
          for (const m of ev.messages) known.current.add(m.id);
          if (fresh.length) setScrollTo(fresh[fresh.length - 1].id);
          const asked = fresh.filter((m) => m.kind === "question").at(-1);
          if (asked) setAskedLive(asked.id);
          setMessages((m) => {
            const next = mergeMessages(m, ev.messages);
            last.current = next[next.length - 1]?.id;
            return next;
          });
          setJob(ev.job);
        },
        () => {},
      );
    }, POLL_EVERY_MS);
    return () => window.clearInterval(t);
  }, [threadId, active]);

  // Each job's step words: earlier jobs once, the current one again whenever its progress or
  // status moves on.
  const jobIds = [...new Set([...messages.map((m) => m.job_id), job?.id].filter((id): id is string => !!id))];
  const jobKey = jobIds.join(",");
  const progressCount = messages.filter((m) => m.kind === "progress").length;
  const currentId = job?.id;
  const currentStatus = job?.status;
  useEffect(() => {
    for (const id of jobKey ? jobKey.split(",") : []) {
      if (fetched.current.has(id) && id !== currentId) continue;
      fetched.current.add(id);
      getSteps(id).then(
        (s) => setSteps((prev) => ({ ...prev, [id]: s })),
        () => fetched.current.delete(id),
      );
    }
  }, [jobKey, currentId, currentStatus, progressCount]);

  useEffect(() => {
    if (!scrollTo) return;
    const reduce = window.matchMedia?.("(prefers-reduced-motion: reduce)").matches;
    document
      .getElementById(`dg-msg-${scrollTo}`)
      ?.scrollIntoView?.({ block: "start", behavior: reduce ? "auto" : "smooth" });
  }, [scrollTo]);

  const totals = liveTotals(base, job);
  const running = job?.status === "running";
  useEffect(() => {
    secondsNow.current = totals.seconds;
  }, [totals.seconds]);
  useEffect(() => {
    if (!running) return;
    const t = window.setInterval(() => setTick((s) => Math.max(s + 1, secondsNow.current)), 1000);
    return () => window.clearInterval(t);
  }, [running]);
  const elapsed = running ? Math.max(tick, totals.seconds) : totals.seconds;

  const ended = loaded && !error && !!job && !isActiveJob(job);
  useEffect(() => {
    if (ended) markSeen(threadId, new Date().toISOString());
  }, [ended, threadId]);

  async function send(text: string) {
    try {
      const r = await sendMessage(threadId, text);
      const mine: Msg = {
        id: `local-${Date.now()}`,
        role: "user",
        kind: "text",
        body: { text },
        created_at: new Date().toISOString(),
        job_id: null,
      };
      setMessages((m) => [...m, mine]);
      setBase(liveTotals(base, job));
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
  const newTask = () => router.push("/delegate");

  if (!loaded) return <Loading />;
  if (error)
    return (
      <div className="mx-auto flex w-full max-w-[1160px] flex-col items-start gap-4 pt-6 md:pt-10">
        <p className="font-mono text-[12.5px] font-medium text-ink-3">Delegate</p>
        <p role="alert" className="text-[15px] text-danger">
          {error}
        </p>
        <Button onClick={newTask}>
          <Plus aria-hidden="true" /> New task
        </Button>
      </div>
    );
  return (
    <DelegateTaskView
      messages={messages}
      job={job}
      isPrivate={isPrivate}
      source={source}
      totals={totals}
      elapsed={elapsed}
      steps={steps}
      fallbackTitle={title}
      threadId={threadId}
      askedLive={askedLive}
      onSend={(t) => void send(t)}
      onStop={() => void stop()}
      onNew={newTask}
    />
  );
}
