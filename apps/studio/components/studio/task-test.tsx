"use client";

import { useCallback, useEffect, useId, useRef, useState } from "react";
import { CheckCircle2, Circle, CircleDot, LoaderCircle, Power, RotateCw, Square, TriangleAlert, XCircle } from "lucide-react";
import { errorMessage } from "@/lib/api";
import {
  cancelPreviewTask,
  endPreview,
  getPreview,
  getPreviewTask,
  getUsageToday,
  isSessionGone,
  listPreviewTaskItems,
  listPreviewTasks,
  restartPreview,
  startPreview,
  startPreviewTask,
  streamPreviewTaskEvents,
  type PreviewTask,
  type PreviewTaskItem,
  type TaskPlan,
  type TaskStatus,
} from "@/lib/data";
import { formatUsd } from "@/lib/money";
import {
  ITEMS_PAGE,
  TERMINAL,
  TEST_CAP_MINUTES,
  applyEvent,
  budgetWarning,
  emptyProgress,
  firstPage,
  followTask,
  pagerLoaded,
  pagerNext,
  pagerPrev,
  taskBody,
  type AgentToday,
  type LimitFields,
  type Pager,
  type Progress,
} from "@/lib/task-test";
import { cn } from "@/lib/utils";
import { Button } from "@/components/ui/button";
import { Input } from "@/components/ui/input";
import { Textarea } from "@/components/ui/textarea";
import { Citation } from "./citation";
import { RichText } from "./rich-text";
import { StatusChip, type Status } from "./status-chip";

const ENDED = "Your test session ended — start again.";
const LOST = "Lost the live view. Refresh to see the latest.";
const POLL_MS = 5000;
const STEPS_SHOWN = 8;

const DEFAULT_PLAN: TaskPlan = {
  shape: "research",
  limits: { timeMinutes: 30, toolCalls: 150, costUsd: 2 },
  concurrency: 3,
  itemConcurrency: 4,
  summary: false,
};

const STATUS: Record<TaskStatus, { chip: Status; label: string }> = {
  queued: { chip: "waiting", label: "Queued" },
  running: { chip: "in_progress", label: "Running" },
  succeeded: { chip: "completed", label: "Finished" },
  failed: { chip: "failed", label: "Failed" },
  cancelled: { chip: "paused", label: "Cancelled" },
  stopped: { chip: "needs_attention", label: "Stopped at a limit" },
  interrupted: { chip: "failed", label: "Interrupted" },
};

/** Each tool step in plain words (the plan's tools, done). */
const STEP_WORDS: Record<string, string> = {
  web_search: "Searched the web",
  read_page: "Read a page",
  fetch_json: "Fetched public data",
  calculator: "Calculated",
  datetime_now: "Checked the date and time",
};

type SessionPhase = "loading" | "idle" | "starting" | "running";

/** The Test tab of a long-running agent: a form to start a task on the private test agent,
 *  its live progress (with Stop and "Simulate a restart"), and its report or items. */
export function TaskTest({ projectId, name, plan }: { projectId: string; name: string; plan?: TaskPlan }) {
  const job = plan ?? DEFAULT_PLAN;
  const headingId = useId();
  const [phase, setPhase] = useState<SessionPhase>("loading");
  const [expiresAt, setExpiresAt] = useState<string | null>(null);
  const [ended, setEnded] = useState(false);
  const [ending, setEnding] = useState(false);
  const [today, setToday] = useState<AgentToday | null>(null);

  const [text, setText] = useState("");
  const [limits, setLimits] = useState<LimitFields>({});
  const [formError, setFormError] = useState<string | null>(null);
  const [submitting, setSubmitting] = useState(false);

  const [task, setTask] = useState<PreviewTask | null>(null);
  const [shownInput, setShownInput] = useState<string | null>(null);
  const [progress, setProgress] = useState<Progress>(emptyProgress);
  // the latest progress, for the stream effect (it resumes after the last seq seen)
  const progressRef = useRef(progress);
  useEffect(() => {
    progressRef.current = progress;
  }, [progress]);
  const [lost, setLost] = useState(false);
  const [follow, setFollow] = useState(0); // bumped to (re)open the event stream
  const [restarting, setRestarting] = useState(false);
  const [stopping, setStopping] = useState(false);
  const [actionError, setActionError] = useState<string | null>(null);

  const taskId = task?.id ?? null;
  const status = shownStatus(task, progress);
  const active = status === "queued" || status === "running";

  const gone = useCallback(() => {
    setPhase("idle");
    setExpiresAt(null);
    setEnded(true);
  }, []);

  /** Show `t` and follow its events from the start. */
  const attach = useCallback((t: PreviewTask, input: string | null) => {
    setTask(t);
    setShownInput(input);
    setProgress(emptyProgress());
    progressRef.current = emptyProgress();
    setLost(false);
    setActionError(null);
    setFollow((n) => n + 1);
  }, []);

  // On arrival: the session that is running, and its running task (or the latest one).
  useEffect(() => {
    let live = true;
    (async () => {
      try {
        const s = await getPreview(projectId);
        if (!live) return;
        if (s.status === "stopped") return setPhase("idle");
        const joined = s.status === "starting" ? await startPreview(projectId) : s;
        if (!live) return;
        setExpiresAt(joined.expiresAt);
        setPhase("running");
        const { tasks } = await listPreviewTasks(projectId);
        if (!live) return;
        const pick = tasks.find((t) => !TERMINAL.has(t.status)) ?? tasks[0];
        if (pick) attach(pick, null);
      } catch (e) {
        if (!live) return;
        if (isSessionGone(e)) gone();
        else setPhase((p) => (p === "loading" ? "idle" : p));
      }
    })();
    return () => {
      live = false;
    };
  }, [projectId, attach, gone]);

  // Today's agent budget, for the warning (none when it can't be read).
  useEffect(() => {
    let live = true;
    getUsageToday().then(
      (u) => live && setToday(u),
      () => {},
    );
    return () => {
      live = false;
    };
  }, [projectId, taskId]);

  // The session ends 15 minutes after it started: say so when the time is up.
  useEffect(() => {
    if (phase !== "running" || !expiresAt) return;
    const t = window.setTimeout(gone, Math.max(0, new Date(expiresAt).getTime() - Date.now()));
    return () => window.clearTimeout(t);
  }, [phase, expiresAt, gone]);

  // The live event stream. Leaving the tab (unmount) or a restart aborts it.
  useEffect(() => {
    if (!taskId || restarting || phase !== "running") return;
    const done = progressRef.current.status;
    if (done && TERMINAL.has(done)) return;
    const ctl = new AbortController();
    const refresh = async () => {
      const t = await getPreviewTask(projectId, taskId);
      if (!ctl.signal.aborted) setTask(t);
      return t;
    };
    void followTask({
      stream: (o) => streamPreviewTaskEvents(projectId, taskId, o),
      after: progressRef.current.lastSeq,
      signal: ctl.signal,
      onEvent: (e) => setProgress((p) => applyEvent(p, e)),
      isOver: async () => TERMINAL.has((await refresh()).status),
    }).then(async (end) => {
      if (ctl.signal.aborted || end === "aborted") return;
      if (end === "lost") setLost(true);
      else await refresh().catch(() => {}); // its result, once it has ended
    });
    return () => ctl.abort();
  }, [projectId, taskId, follow, restarting, phase]);

  // Usage and status every 5 s while the task runs (the stream doesn't carry them).
  useEffect(() => {
    if (!taskId || !active || phase !== "running") return;
    const t = window.setInterval(() => {
      getPreviewTask(projectId, taskId).then(setTask, (e) => {
        if (isSessionGone(e)) gone();
      });
    }, POLL_MS);
    return () => window.clearInterval(t);
  }, [projectId, taskId, active, phase, gone]);

  async function start() {
    const parsed = taskBody(job, { text, limits });
    if ("error" in parsed) return setFormError(parsed.error);
    setFormError(null);
    setSubmitting(true);
    try {
      const run = async () => {
        if (phase !== "running") await openSession();
        return startPreviewTask(projectId, parsed.body);
      };
      let t: PreviewTask;
      try {
        t = await run();
      } catch (e) {
        if (!isSessionGone(e)) throw e;
        await openSession(); // the session ended meanwhile: start a new one and try once more
        t = await startPreviewTask(projectId, parsed.body);
      }
      attach(t, parsed.body.input !== undefined ? String(parsed.body.input) : null);
    } catch (e) {
      setFormError(errorMessage(e, "The task didn't start — try again."));
      setPhase((p) => (p === "starting" ? "idle" : p));
    } finally {
      setSubmitting(false);
    }
  }

  async function openSession() {
    setPhase("starting");
    const s = await startPreview(projectId);
    setExpiresAt(s.expiresAt);
    setEnded(false);
    setPhase("running");
  }

  async function stop() {
    if (!taskId) return;
    setStopping(true);
    setActionError(null);
    try {
      setTask(await cancelPreviewTask(projectId, taskId));
    } catch (e) {
      if (isSessionGone(e)) gone();
      else setActionError(errorMessage(e, "Couldn't stop the task — try again."));
    } finally {
      setStopping(false);
    }
  }

  async function restart() {
    setRestarting(true);
    setActionError(null);
    setLost(false);
    try {
      await restartPreview(projectId);
    } catch (e) {
      if (isSessionGone(e)) gone();
      else setActionError(errorMessage(e, "The agent didn't come back — try again."));
    } finally {
      setRestarting(false); // the stream opens again after the last event seen
    }
  }

  async function end() {
    setEnding(true);
    try {
      await endPreview(projectId);
      setPhase("idle");
      setExpiresAt(null);
      setEnded(false);
    } catch (e) {
      setActionError(errorMessage(e, "Couldn't end the session — try again."));
    } finally {
      setEnding(false);
    }
  }

  const costLimit = limitNumber(limits.costUsd) ?? job.limits.costUsd;
  const warning = budgetWarning(costLimit, today);
  const busy = submitting || phase === "starting" || phase === "loading";
  const batch = job.shape === "batch";

  return (
    <section aria-labelledby={headingId} className="flex min-w-0 flex-col gap-4">
      <div>
        <h2 id={headingId} className="text-xl font-semibold text-text">
          Try your agent
        </h2>
        <p className="mt-1 text-[13px] text-muted">
          Give {name} a task on a private copy of your agent. Nothing here reaches your customers.
        </p>
      </div>

      {phase === "running" ? (
        <div className="flex flex-wrap items-center justify-between gap-x-3 gap-y-1 rounded-card border border-border bg-primary-soft px-4 py-2">
          <p className="min-w-0 text-[13px] text-text">
            Private test session{expiresAt ? ` · ends at ${clock(expiresAt)}` : ""}
          </p>
          <Button variant="tertiary" size="sm" onClick={end} disabled={ending || restarting} className="shrink-0">
            <Power aria-hidden="true" /> {ending ? "Ending…" : "End session"}
          </Button>
        </div>
      ) : ended ? (
        <p role="status" className="rounded-card border border-border bg-surface px-4 py-2 text-[13px] text-text">
          {ENDED}
        </p>
      ) : null}

      <form
        className="flex flex-col gap-3 rounded-card border border-border bg-surface p-5"
        onSubmit={(e) => {
          e.preventDefault();
          if (!active && !busy) void start();
        }}
      >
        <TaskField batch={batch} value={text} onChange={setText} />
        <LimitInputs plan={job} value={limits} onChange={setLimits} />
        <p className="text-[13px] text-muted">Test tasks stop after {TEST_CAP_MINUTES} minutes.</p>
        {warning ? (
          <p role="status" className="flex items-start gap-2 text-[13px] text-text">
            <TriangleAlert className="mt-0.5 size-4 shrink-0 text-warning" aria-hidden="true" />
            {warning}
          </p>
        ) : null}
        {formError ? (
          <p role="alert" className="text-[13px] text-danger">
            {formError}
          </p>
        ) : null}
        <div className="flex flex-wrap items-center justify-between gap-3">
          <p className="text-xs text-muted">
            {active
              ? "Stop the task, or wait for it to finish, to start another."
              : phase === "starting"
                ? "Starting your agent. The first start can take a minute."
                : "Zerolag starts a private copy of your agent if it isn't running."}
          </p>
          <Button type="submit" disabled={active || busy}>
            {busy && phase !== "loading" ? (
              <>
                <LoaderCircle className="motion-safe:animate-spin" aria-hidden="true" /> Starting…
              </>
            ) : (
              "Start task"
            )}
          </Button>
        </div>
      </form>

      {task ? (
        <ProgressPanel
          task={task}
          status={status}
          input={shownInput}
          progress={progress}
          lost={lost}
          restarting={restarting}
          stopping={stopping}
          error={actionError}
          onStop={stop}
          onRestart={restart}
        />
      ) : null}

      {task && status && TERMINAL.has(status) ? (
        batch || task.shape === "batch" ? (
          <BatchResult projectId={projectId} task={task} />
        ) : (
          <Report result={task.result} />
        )
      ) : null}
    </section>
  );
}

function shownStatus(task: PreviewTask | null, p: Progress): TaskStatus | null {
  // whichever has seen the end wins: the stream's final event or the polled task
  if (p.status && TERMINAL.has(p.status)) return p.status;
  if (task && TERMINAL.has(task.status)) return task.status;
  return p.status ?? task?.status ?? null;
}

function limitNumber(raw: string | undefined): number | null {
  const n = Number(raw?.trim());
  return raw?.trim() && Number.isFinite(n) && n > 0 ? n : null;
}

const clock = (iso: string) => new Date(iso).toLocaleTimeString([], { hour: "numeric", minute: "2-digit" });

function TaskField({ batch, value, onChange }: { batch: boolean; value: string; onChange: (v: string) => void }) {
  const id = useId();
  const hint = useId();
  return (
    <div className="flex flex-col gap-1.5">
      <label htmlFor={id} className="text-[13px] font-medium text-text">
        {batch ? "Items" : "Task"}
      </label>
      <p id={hint} className="text-xs text-muted">
        {batch ? "One item per line, or a JSON array." : "What should the agent work on?"}
      </p>
      <Textarea
        id={id}
        aria-describedby={hint}
        value={value}
        onChange={(e) => onChange(e.target.value)}
        placeholder={batch ? "Acme Inc\nGlobex\nInitech" : "Research a topic and write a report with sources…"}
        className={cn("min-h-24", batch && "font-mono text-[13px]")}
      />
    </div>
  );
}

function LimitInputs({ plan, value, onChange }: { plan: TaskPlan; value: LimitFields; onChange: (v: LimitFields) => void }) {
  const fields = [
    { key: "timeMinutes", label: "Minutes", hint: String(Math.min(plan.limits.timeMinutes, TEST_CAP_MINUTES)), step: "1" },
    { key: "toolCalls", label: "Tool calls", hint: String(plan.limits.toolCalls), step: "1" },
    { key: "costUsd", label: "Cost (USD)", hint: plan.limits.costUsd.toFixed(2), step: "0.01" },
  ] as const;
  return (
    <details className="group rounded-input border border-border px-3 py-2">
      <summary className="cursor-pointer text-[13px] font-medium text-text focus-visible:ring-2 focus-visible:ring-primary focus-visible:outline-none">
        Lower the limits (optional)
      </summary>
      <p className="mt-2 text-xs text-muted">Each can only be lower than the plan&apos;s.</p>
      <div className="mt-2 grid grid-cols-1 gap-3 sm:grid-cols-3">
        {fields.map((f) => (
          <LimitInput
            key={f.key}
            label={f.label}
            placeholder={f.hint}
            step={f.step}
            value={value[f.key] ?? ""}
            onChange={(v) => onChange({ ...value, [f.key]: v })}
          />
        ))}
      </div>
    </details>
  );
}

function LimitInput(props: { label: string; placeholder: string; step: string; value: string; onChange: (v: string) => void }) {
  const id = useId();
  return (
    <div className="flex flex-col gap-1">
      <label htmlFor={id} className="text-xs font-medium text-text">
        {props.label}
      </label>
      <Input
        id={id}
        type="number"
        inputMode="decimal"
        min="0"
        step={props.step}
        placeholder={props.placeholder}
        value={props.value}
        onChange={(e) => props.onChange(e.target.value)}
      />
    </div>
  );
}

function duration(s: number): string {
  if (s < 60) return `${Math.round(s)} s`;
  const m = Math.floor(s / 60);
  return `${m} min ${Math.round(s % 60)} s`;
}

function ProgressPanel(props: {
  task: PreviewTask;
  status: TaskStatus | null;
  input: string | null;
  progress: Progress;
  lost: boolean;
  restarting: boolean;
  stopping: boolean;
  error: string | null;
  onStop: () => void;
  onRestart: () => void;
}) {
  const { task, status, progress } = props;
  const headingId = useId();
  const shown = status ? STATUS[status] : STATUS.queued;
  const active = status === "queued" || status === "running";
  const usage = task.usage;
  const limits = task.limits;
  const itemsDone = Math.max(progress.itemsDone, task.progress.items_done);
  const why = progress.error ?? task.error ?? (status === "stopped" ? progress.limit : null);
  const note = progress.note ?? (task.progress.last_note ? { text: task.progress.last_note, sources: [] } : null);
  const steps = progress.steps.slice(-STEPS_SHOWN);
  return (
    <section aria-labelledby={headingId} className="rounded-card border border-border bg-surface p-5">
      <div className="flex flex-wrap items-center justify-between gap-2">
        <div className="flex min-w-0 items-center gap-2">
          <h3 id={headingId} className="text-[15px] font-semibold text-text">
            Task progress
          </h3>
          <span role="status">
            <StatusChip status={shown.chip} label={shown.label} />
          </span>
        </div>
        {active ? (
          <div className="flex flex-wrap gap-2">
            <Button variant="secondary" size="sm" onClick={props.onRestart} disabled={props.restarting || props.stopping}>
              <RotateCw className={cn(props.restarting && "motion-safe:animate-spin")} aria-hidden="true" />
              {props.restarting ? "Restarting…" : "Simulate a restart"}
            </Button>
            <Button variant="secondary" size="sm" onClick={props.onStop} disabled={props.stopping || props.restarting}>
              <Square aria-hidden="true" /> {props.stopping ? "Stopping…" : "Stop"}
            </Button>
          </div>
        ) : null}
      </div>
      {props.input ? <p className="mt-2 line-clamp-2 text-[13px] text-muted">{props.input}</p> : null}

      <ul aria-label="Usage against the limits" className="mt-3 flex flex-wrap gap-x-4 gap-y-1 text-xs text-muted">
        <li>
          {formatUsd(usage.cost_usd ?? 0)} of {formatUsd(limits.cost_usd)}
        </li>
        <li>
          {duration(usage.running_s ?? 0)} of {limits.time_minutes} min
        </li>
        <li>
          {usage.tool_calls ?? 0} of {limits.tool_calls} tool calls
        </li>
        {task.shape === "batch" && task.progress.items_total ? (
          <li className="font-medium text-text">
            {itemsDone} of {task.progress.items_total} items
          </li>
        ) : null}
      </ul>

      {props.restarting ? (
        <p role="status" className="mt-3 text-[13px] text-muted">
          Restarting the agent. The task carries on from where it was.
        </p>
      ) : null}
      {props.lost ? (
        <p role="alert" className="mt-3 text-[13px] text-danger">
          {LOST}
        </p>
      ) : null}
      {props.error ? (
        <p role="alert" className="mt-3 text-[13px] text-danger">
          {props.error}
        </p>
      ) : null}
      {why && status && !active ? <p className="mt-3 text-[13px] text-text">{why}</p> : null}

      {progress.plan.length ? (
        <div className="mt-4">
          <p className="text-xs font-medium text-muted">Plan</p>
          <ul aria-label="Plan" className="mt-1.5 flex flex-col gap-1.5">
            {progress.plan.map((item, i) => (
              <li key={i} className="flex items-start gap-2 text-[13px] text-text">
                {item.status === "done" ? (
                  <CheckCircle2 className="mt-0.5 size-4 shrink-0 text-success" aria-hidden="true" />
                ) : item.status === "doing" ? (
                  <CircleDot className="mt-0.5 size-4 shrink-0 text-primary" aria-hidden="true" />
                ) : (
                  <Circle className="mt-0.5 size-4 shrink-0 text-muted" aria-hidden="true" />
                )}
                <span className={cn(item.status === "done" && "text-muted")}>{item.text}</span>
                <span className="sr-only">
                  {item.status === "done" ? "(done)" : item.status === "doing" ? "(in progress)" : "(to do)"}
                </span>
              </li>
            ))}
          </ul>
        </div>
      ) : null}

      {note ? (
        <div className="mt-4">
          <p className="text-xs font-medium text-muted">Latest note</p>
          <p className="mt-1 text-[13px] leading-5 text-text">{note.text}</p>
          {note.sources.length ? (
            <ul aria-label="Note sources" className="mt-2 flex flex-wrap gap-1.5">
              {note.sources.slice(0, 5).map((s) => (
                <li key={s} className="max-w-full">
                  <SourceLink url={s} />
                </li>
              ))}
            </ul>
          ) : null}
        </div>
      ) : null}

      {steps.length ? (
        <div className="mt-4">
          <p className="text-xs font-medium text-muted">Steps</p>
          <ol aria-label="Steps" className="mt-1.5 flex flex-col gap-1">
            {steps.map((s) => (
              <li key={s.seq} className="flex items-start gap-2 text-[13px] text-text">
                {s.ok ? (
                  <CheckCircle2 className="mt-0.5 size-4 shrink-0 text-success" aria-hidden="true" />
                ) : (
                  <XCircle className="mt-0.5 size-4 shrink-0 text-danger" aria-hidden="true" />
                )}
                <span className="min-w-0">
                  {s.item != null ? <span className="text-muted">Item {s.item + 1}: </span> : null}
                  {STEP_WORDS[s.name] ?? s.name}
                  {!s.ok ? <span className="text-danger"> — {s.error ?? "it failed"}</span> : null}
                  {s.urls[0] ? <span className="block truncate text-xs text-muted">{s.urls[0]}</span> : null}
                </span>
              </li>
            ))}
          </ol>
        </div>
      ) : null}

      {active && !progress.plan.length && !note && !steps.length ? (
        <p className="mt-4 text-[13px] text-muted">Waiting for the agent&apos;s first step…</p>
      ) : null}
    </section>
  );
}

function SourceLink({ url }: { url: string }) {
  if (!/^https?:\/\//i.test(url)) return <Citation source={url} />;
  return (
    <a
      href={url}
      target="_blank"
      rel="noopener noreferrer"
      className="inline-flex max-w-full rounded-full focus-visible:ring-2 focus-visible:ring-primary focus-visible:outline-none"
    >
      <Citation source={url} />
    </a>
  );
}

function Report({ result }: { result: unknown }) {
  const headingId = useId();
  if (result === undefined || result === null || result === "") return null;
  return (
    <section aria-labelledby={headingId} className="rounded-card border border-border bg-surface p-5">
      <h3 id={headingId} className="text-[15px] font-semibold text-text">
        Report
      </h3>
      <div className="mt-3 text-[15px] leading-6 text-text">
        {typeof result === "string" ? (
          <RichText text={result} links />
        ) : (
          <pre
            tabIndex={0}
            aria-label="JSON result"
            className="max-h-[420px] overflow-auto rounded-input bg-surface-muted p-4 font-mono text-[13px] leading-relaxed break-words whitespace-pre-wrap"
          >
            <code>{JSON.stringify(result, null, 2)}</code>
          </pre>
        )}
      </div>
    </section>
  );
}

const shortText = (v: unknown, max = 200) => {
  const t = typeof v === "string" ? v : v == null ? "" : JSON.stringify(v);
  return t.length > max ? `${t.slice(0, max - 1)}…` : t;
};

const ITEM_STATUS: Record<string, string> = {
  succeeded: "Done",
  failed: "Failed",
  skipped: "Skipped",
  running: "Running",
  queued: "Waiting",
};

/** A batch's items, 50 at a time (never all of them at once), and its summary. */
function BatchResult({ projectId, task }: { projectId: string; task: PreviewTask }) {
  const headingId = useId();
  const [pager, setPager] = useState<Pager>(firstPage);
  // the page loaded last, by its cursor: a page still loading shows as loading
  const [loaded, setLoaded] = useState<{ cursor: string | null; items: PreviewTaskItem[] | null; error: string | null } | null>(
    null,
  );
  const current = loaded && loaded.cursor === pager.cursor ? loaded : null;
  const items = current?.items ?? null;
  const error = current?.error ?? null;
  const summary = (task.result as { summary?: unknown } | null | undefined)?.summary;

  useEffect(() => {
    let live = true;
    const cursor = pager.cursor;
    listPreviewTaskItems(projectId, task.id, cursor, ITEMS_PAGE).then(
      (page) => {
        if (!live) return;
        setLoaded({ cursor, items: page.items, error: null });
        setPager((p) => (p.cursor !== cursor || p.next === page.next_cursor ? p : pagerLoaded(p, page.next_cursor)));
      },
      (e) => live && setLoaded({ cursor, items: null, error: errorMessage(e, "Couldn't load the items — try again.") }),
    );
    return () => {
      live = false;
    };
  }, [projectId, task.id, pager.cursor]);

  const first = pager.at * ITEMS_PAGE + 1;
  return (
    <section aria-labelledby={headingId} className="rounded-card border border-border bg-surface p-5">
      <h3 id={headingId} className="text-[15px] font-semibold text-text">
        Items
      </h3>
      {typeof summary === "string" && summary ? (
        <div className="mt-3 rounded-input bg-surface-muted p-4 text-[15px] leading-6 text-text">
          <p className="mb-1 text-xs font-medium text-muted">Summary</p>
          <RichText text={summary} links />
        </div>
      ) : null}
      {error ? (
        <p role="alert" className="mt-3 text-[13px] text-danger">
          {error}
        </p>
      ) : !items ? (
        <p role="status" className="mt-3 text-[13px] text-muted">
          Loading the items…
        </p>
      ) : (
        <>
          <div className="mt-3 overflow-x-auto">
            <table className="w-full min-w-[480px] border-collapse text-left text-[13px]">
              <thead>
                <tr className="border-b border-border text-xs text-muted">
                  <th scope="col" className="py-2 pr-3 font-medium">#</th>
                  <th scope="col" className="py-2 pr-3 font-medium">Item</th>
                  <th scope="col" className="py-2 pr-3 font-medium">Status</th>
                  <th scope="col" className="py-2 font-medium">Result</th>
                </tr>
              </thead>
              <tbody>
                {items.map((it) => (
                  <tr key={it.index} className="border-b border-border align-top last:border-0">
                    <td className="py-2 pr-3 text-muted">{it.index + 1}</td>
                    <td className="max-w-[16rem] py-2 pr-3 break-words text-text">{shortText(it.input)}</td>
                    <td className="py-2 pr-3 whitespace-nowrap text-text">{ITEM_STATUS[it.status] ?? it.status}</td>
                    <td className="py-2 break-words">
                      {it.error ? <span className="text-danger">{it.error}</span> : <span className="text-text">{shortText(it.result, 400)}</span>}
                    </td>
                  </tr>
                ))}
              </tbody>
            </table>
          </div>
          <div className="mt-3 flex flex-wrap items-center justify-between gap-2">
            <p className="text-xs text-muted">
              {items.length ? `Items ${first}–${first + items.length - 1}` : "No items."}
            </p>
            <div className="flex gap-2">
              <Button variant="secondary" size="sm" disabled={pager.at === 0} onClick={() => setPager(pagerPrev)}>
                Previous
              </Button>
              <Button variant="secondary" size="sm" disabled={!pager.next} onClick={() => setPager(pagerNext)}>
                Next
              </Button>
            </div>
          </div>
        </>
      )}
    </section>
  );
}
