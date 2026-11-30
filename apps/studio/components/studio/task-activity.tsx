"use client";

import { useCallback, useEffect, useMemo, useState } from "react";
import Link from "next/link";
import { Activity, CheckCircle2, CloudOff, FlaskConical, Info, RefreshCw, Rocket, XCircle } from "lucide-react";
import { errorMessage } from "@/lib/api";
import { getProjectTask, listMatchingTasks, listProjectTasks, type Task, type TaskDetail, type TaskItem, type RunSource } from "@/lib/data";
import { formatUsd } from "@/lib/money";
import { applyEvent, emptyProgress } from "@/lib/task-test";
import { timeline } from "@/lib/task-timeline";
import { relativeTime } from "@/components/studio/agent-row";
import { EmptyState } from "@/components/studio/empty-state";
import { StatusChip } from "@/components/studio/status-chip";
import { PlanList, Report, SourceLink, STATUS_CHIP } from "@/components/studio/task-view";
import { Button, buttonVariants } from "@/components/ui/button";
import { Skeleton } from "@/components/ui/skeleton";
import { Sheet, SheetContent, SheetDescription, SheetHeader, SheetTitle } from "@/components/ui/sheet";
import { cn } from "@/lib/utils";

const SOURCE_LABEL: Record<RunSource, string> = { deployed: "Deployed agent", test: "Test session" };
const EPHEMERAL = "Tasks from a test session disappear when the session ends.";
const FILTERS = [
  { label: "All", status: null },
  { label: "Running", status: "running" },
  { label: "Finished", status: "succeeded" },
  { label: "Failed", status: "problem" },
] as const;

const fullTime = (iso: string) =>
  new Date(iso).toLocaleString("en-US", { month: "short", day: "numeric", hour: "numeric", minute: "2-digit", second: "2-digit" });

function seconds(s: number): string {
  if (s < 60) return `${Math.round(s)} s`;
  const m = Math.floor(s / 60);
  return `${m} min ${Math.round(s % 60)} s`;
}

const taskTitle = (t: Task) => (t.shape === "batch" ? "Batch task" : t.shape === "research" ? "Research task" : "Task");

// The agent filters on one status, so "Failed" fetches all tasks and keeps the ones that ended
// with a problem, reading a few pages on when one has none (listMatchingTasks).
const PROBLEM = ["failed", "stopped", "cancelled", "interrupted"];
const apiStatus = (f: string | null) => (f === "problem" ? null : f);
const matches = (f: string | null, t: Task) => f !== "problem" || PROBLEM.includes(t.status ?? "");

function TaskStatusChip({ status }: { status: Task["status"] }) {
  const s = status ? STATUS_CHIP[status] : null;
  return s ? <StatusChip status={s.chip} label={s.label} /> : <StatusChip status="waiting" label="Unknown" />;
}

/** When, how long, what it cost and how many tool calls (what the agent reported). */
function taskMeta(t: Task): string[] {
  return [
    t.createdAt ? relativeTime(t.createdAt) : null,
    t.usage.runningS != null ? seconds(t.usage.runningS) : null,
    t.usage.costUsd != null ? formatUsd(t.usage.costUsd) : null,
    t.usage.toolCalls != null ? `${t.usage.toolCalls} tool call${t.usage.toolCalls === 1 ? "" : "s"}` : null,
  ].filter((m): m is string => !!m);
}

function TaskLine({ task, onOpen }: { task: Task; onOpen: (t: Task) => void }) {
  const meta = taskMeta(task);
  const items = task.shape === "batch" && task.progress.itemsTotal ? `${task.progress.itemsDone ?? 0} of ${task.progress.itemsTotal} items` : null;
  return (
    <li>
      <button
        type="button"
        onClick={() => onOpen(task)}
        className="flex w-full flex-wrap items-center gap-x-3 gap-y-2 px-4 py-3 text-left outline-none hover:bg-surface-muted focus-visible:ring-2 focus-visible:ring-primary focus-visible:ring-inset"
      >
        <span className="min-w-0 flex-1 basis-48">
          <span className="block truncate text-[15px] font-medium text-text">
            {taskTitle(task)}
            {task.progress.lastNote ? <span className="font-normal text-muted"> · {task.progress.lastNote}</span> : null}
          </span>
          <span className="block text-[13px] text-muted">
            {task.createdAt ? (
              <time dateTime={task.createdAt} title={fullTime(task.createdAt)}>
                {meta[0]}
              </time>
            ) : null}
            {meta.slice(task.createdAt ? 1 : 0).map((m) => ` · ${m}`)}
            {items ? ` · ${items}` : ""}
          </span>
        </span>
        <TaskStatusChip status={task.status} />
      </button>
    </li>
  );
}

function Field({ label, children }: { label: string; children: React.ReactNode }) {
  return (
    <div className="flex flex-col gap-1">
      <dt className="text-xs font-medium tracking-[0.08em] text-muted uppercase">{label}</dt>
      <dd className="text-[15px] leading-6 text-text">{children}</dd>
    </div>
  );
}

function Note({ children }: { children: React.ReactNode }) {
  return (
    <p className="flex items-start gap-2 text-[13px] text-muted">
      <Info className="mt-0.5 size-3.5 shrink-0" aria-hidden="true" />
      {children}
    </p>
  );
}

const shortText = (v: string | null, max = 200) => (v && v.length > max ? `${v.slice(0, max - 1)}…` : (v ?? ""));

function Timeline({ detail }: { detail: TaskDetail }) {
  const entries = useMemo(() => timeline(detail.events), [detail.events]);
  const plan = useMemo(() => detail.events.reduce(applyEvent, emptyProgress()).plan, [detail.events]);
  return (
    <>
      {plan.length ? (
        <div>
          <h4 className="text-xs font-medium text-muted">Plan</h4>
          <PlanList items={plan} />
        </div>
      ) : null}
      <div>
        <h4 className="text-xs font-medium text-muted">Timeline</h4>
        {entries.length ? (
          <ol aria-label="Timeline" className="mt-1.5 flex flex-col gap-2">
            {entries.map((e) => (
              <li key={e.seq} className="flex items-start gap-2 text-[13px] text-text">
                {e.kind === "tool" ? (
                  e.ok ? (
                    <CheckCircle2 className="mt-0.5 size-4 shrink-0 text-success" aria-hidden="true" />
                  ) : (
                    <XCircle className="mt-0.5 size-4 shrink-0 text-danger" aria-hidden="true" />
                  )
                ) : (
                  <span className="mt-1.5 ml-1.5 mr-0.5 size-1.5 shrink-0 rounded-full bg-muted" aria-hidden="true" />
                )}
                <span className="min-w-0">
                  <span className={cn(e.kind === "status" && "font-medium")}>
                    {e.kind === "tool" ? <span className="sr-only">{e.ok ? "Worked: " : "Failed: "}</span> : null}
                    {e.text}
                  </span>
                  {e.detail ? <span className={cn("block", e.ok === false ? "text-danger" : "text-muted")}>{e.detail}</span> : null}
                  {e.sources?.length ? (
                    <ul aria-label="Note sources" className="mt-1.5 flex flex-wrap gap-1.5">
                      {e.sources.slice(0, 5).map((s) => (
                        <li key={s} className="max-w-full">
                          <SourceLink url={s} />
                        </li>
                      ))}
                    </ul>
                  ) : null}
                </span>
              </li>
            ))}
          </ol>
        ) : (
          <p className="mt-1.5 text-[13px] text-muted">No events were kept for this task.</p>
        )}
        {detail.moreEvents ? <p className="mt-2 text-[13px] text-muted">Showing the first {detail.events.length} events.</p> : null}
      </div>
    </>
  );
}

function ItemsTable({ items, total, more }: { items: TaskItem[]; total: number | null; more: boolean }) {
  const label: Record<string, string> = { succeeded: "Done", failed: "Failed", skipped: "Skipped", running: "Running", queued: "Waiting" };
  return (
    <div>
      <h4 className="text-xs font-medium text-muted">Items</h4>
      <div className="mt-1.5 overflow-x-auto">
        <table className="w-full min-w-[420px] border-collapse text-left text-[13px]">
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
                <td className="max-w-[12rem] py-2 pr-3 break-words text-text">{shortText(it.input, 120)}</td>
                <td className="py-2 pr-3 whitespace-nowrap text-text">{label[it.status ?? ""] ?? it.status ?? ""}</td>
                <td className="py-2 break-words">
                  {it.error ? <span className="text-danger">{it.error}</span> : <span className="text-text">{shortText(it.result, 300)}</span>}
                </td>
              </tr>
            ))}
          </tbody>
        </table>
      </div>
      {more || (total != null && total > items.length) ? (
        <p className="mt-2 text-[13px] text-muted">Showing the first {items.length} items.</p>
      ) : null}
    </div>
  );
}

/** The side panel with one task: its timeline, items and result. */
function TaskDetailPanel({ projectId, task, onClose }: { projectId: string; task: Task | null; onClose: () => void }) {
  const [full, setFull] = useState<{ id: string; detail: TaskDetail } | null>(null);
  const [error, setError] = useState<{ id: string; message: string } | null>(null);
  const [last, setLast] = useState<Task | null>(null);
  if (task && task !== last) {
    setLast(task);
    setFull(null);
    setError(null);
  }
  useEffect(() => {
    if (!task) return;
    let live = true;
    getProjectTask(projectId, task.id).then(
      (d) => live && setFull({ id: task.id, detail: d }),
      (e) => live && setError({ id: task.id, message: errorMessage(e, "Couldn't load the full task.") }),
    );
    return () => {
      live = false;
    };
  }, [projectId, task]);
  const current = task ?? last;
  const detail = current && full?.id === current.id ? full.detail : null;
  const shown: Task | null = detail ?? current;
  const failedToLoad = current && error?.id === current.id ? error.message : null;
  const batch = shown?.shape === "batch";
  return (
    <Sheet open={!!task} onOpenChange={(o) => !o && onClose()}>
      <SheetContent side="right" className="w-full gap-0 overflow-y-auto sm:max-w-xl">
        <SheetHeader className="border-b border-border p-5">
          <SheetTitle className="text-xl font-semibold text-text">Task details</SheetTitle>
          <SheetDescription>{shown?.createdAt ? fullTime(shown.createdAt) : ""}</SheetDescription>
        </SheetHeader>
        {shown ? (
          <div className="flex flex-col gap-5 p-5">
            <dl className="grid grid-cols-2 gap-5">
              <Field label="Status">
                <TaskStatusChip status={shown.status} />
              </Field>
              <Field label="Kind">{taskTitle(shown)}</Field>
              {shown.usage.runningS != null ? <Field label="Time">{seconds(shown.usage.runningS)}</Field> : null}
              {shown.usage.costUsd != null ? <Field label="Cost">{formatUsd(shown.usage.costUsd)}</Field> : null}
              {shown.usage.toolCalls != null ? <Field label="Tool calls">{shown.usage.toolCalls}</Field> : null}
              {batch && shown.progress.itemsTotal ? (
                <Field label="Items">
                  {shown.progress.itemsDone ?? 0} of {shown.progress.itemsTotal}
                </Field>
              ) : null}
            </dl>
            {shown.error ? <p className="text-[14px] text-text">{shown.error}</p> : null}
            {failedToLoad ? (
              <Note>{failedToLoad} Showing the task as the list has it.</Note>
            ) : !detail ? (
              <p role="status" className="text-[13px] text-muted">
                Loading the timeline…
              </p>
            ) : (
              <>
                <Timeline detail={detail} />
                {batch && detail.items.length ? (
                  <ItemsTable items={detail.items} total={detail.progress.itemsTotal} more={!!detail.itemsNextCursor} />
                ) : null}
              </>
            )}
            <Report result={shown.result} />
            {shown.truncated ? <Note>Some fields are long and were cut short.</Note> : null}
          </div>
        ) : null}
      </SheetContent>
    </Sheet>
  );
}

/** A long-running agent's tasks, from its own history: deployed copy first, else its test session. */
export function TaskActivity({ projectId }: { projectId: string }) {
  const [source, setSource] = useState<RunSource | null | undefined>(undefined);
  const [tasks, setTasks] = useState<Task[]>([]);
  const [cursor, setCursor] = useState<string | null>(null);
  const [failed, setFailed] = useState<string | null>(null);
  const [unreadable, setUnreadable] = useState<string | null>(null);
  const [loadingMore, setLoadingMore] = useState(false);
  const [moreError, setMoreError] = useState<string | null>(null);
  const [open, setOpen] = useState<Task | null>(null);
  const [attempt, setAttempt] = useState(0);
  const [filter, setFilter] = useState<string | null>(null);

  useEffect(() => {
    let live = true;
    listMatchingTasks(
      (cursor) => listProjectTasks(projectId, { cursor, status: apiStatus(filter) }),
      (t) => matches(filter, t),
    ).then(
      (p) => {
        if (!live) return;
        setSource(p.source);
        setTasks(p.tasks);
        setCursor(p.nextCursor);
        setUnreadable(p.error ?? null);
        setFailed(null);
      },
      (e) => live && setFailed(errorMessage(e, "Check your connection and try again.")),
    );
    return () => {
      live = false;
    };
  }, [projectId, attempt, filter]);

  const refresh = useCallback(() => setAttempt((n) => n + 1), []);

  async function more() {
    if (!cursor || loadingMore) return;
    setLoadingMore(true);
    setMoreError(null);
    try {
      const p = await listMatchingTasks(
        (c) => listProjectTasks(projectId, { cursor: c, status: apiStatus(filter) }),
        (t) => matches(filter, t),
        cursor,
      );
      setTasks((all) => [...all, ...p.tasks.filter((t) => !all.some((x) => x.id === t.id))]);
      setCursor(p.nextCursor);
    } catch (e) {
      setMoreError(errorMessage(e, "Couldn't load more tasks — try again."));
    } finally {
      setLoadingMore(false);
    }
  }

  const base = `/agents/${projectId}`;
  return (
    <section aria-labelledby="act-h" className="flex flex-col gap-4">
      <div className="flex flex-wrap items-center justify-between gap-3">
        <div className="flex flex-wrap items-center gap-2">
          <h2 id="act-h" className="text-xl font-semibold text-text">
            Activity
          </h2>
          {source ? (
            <span className="inline-flex items-center gap-1.5 rounded-full border border-border bg-surface px-2.5 py-0.5 text-xs font-medium text-text">
              {source === "deployed" ? <Rocket className="size-3.5" aria-hidden="true" /> : <FlaskConical className="size-3.5" aria-hidden="true" />}
              {SOURCE_LABEL[source]}
            </span>
          ) : null}
        </div>
        {source !== undefined && !failed ? (
          <Button variant="secondary" size="sm" onClick={refresh}>
            <RefreshCw aria-hidden="true" /> Refresh
          </Button>
        ) : null}
      </div>

      {source ? (
        <div role="group" aria-label="Filter tasks" className="flex flex-wrap gap-2">
          {FILTERS.map((f) => (
            <Button
              key={f.label}
              size="sm"
              variant={f.status === filter ? "primary" : "secondary"}
              aria-pressed={f.status === filter}
              onClick={() => setFilter(f.status)}
            >
              {f.label}
            </Button>
          ))}
        </div>
      ) : null}

      {failed ? (
        <EmptyState icon={CloudOff} title="Can't load this agent's tasks" body={failed} action={<Button onClick={refresh}>Retry</Button>} />
      ) : source === undefined ? (
        <div aria-busy="true" className="flex flex-col gap-3">
          {[0, 1, 2].map((n) => (
            <Skeleton key={n} className="h-[64px] rounded-card" />
          ))}
        </div>
      ) : source === null ? (
        <EmptyState
          icon={Activity}
          title="Deploy or start a test session to see tasks."
          body={`Tasks are kept by the running agent. ${EPHEMERAL}`}
          action={
            <div className="flex flex-wrap justify-center gap-2">
              <Link href={`${base}/test`} className={buttonVariants({ variant: "secondary" })}>
                <FlaskConical aria-hidden="true" /> Start a test session
              </Link>
              <Link href={`${base}/deploy`} className={buttonVariants()}>
                <Rocket aria-hidden="true" /> Deploy the agent
              </Link>
            </div>
          }
        />
      ) : (
        <>
          {source === "test" ? <Note>{EPHEMERAL}</Note> : null}
          {unreadable && tasks.length === 0 ? (
            <EmptyState icon={CloudOff} title={unreadable} body="The agent is running but didn't answer with its tasks. Try again in a moment." action={<Button onClick={refresh}>Retry</Button>} />
          ) : tasks.length === 0 ? (
            <EmptyState
              icon={Activity}
              title={filter ? "No tasks with this status" : "No tasks yet"}
              body={
                filter
                  ? cursor
                    ? "None among the latest tasks. Load more to look further back."
                    : "Try another filter."
                  : source === "deployed"
                    ? "Start a task through your agent's endpoint and it appears here, with its timeline and result."
                    : "Start a task in the Test tab and it appears here."
              }
            />
          ) : (
            <ul aria-label="Tasks" className="divide-y divide-border overflow-hidden rounded-card border border-border bg-surface">
              {tasks.map((t) => (
                <TaskLine key={t.id} task={t} onOpen={setOpen} />
              ))}
            </ul>
          )}
          {cursor ? (
            <div className="flex flex-col items-center gap-2">
              <Button variant="secondary" onClick={more} disabled={loadingMore}>
                {loadingMore ? "Loading…" : "Load more"}
              </Button>
              {moreError ? <p className="text-[13px] text-muted">{moreError}</p> : null}
            </div>
          ) : null}
        </>
      )}
      <TaskDetailPanel projectId={projectId} task={open} onClose={() => setOpen(null)} />
    </section>
  );
}
