"use client";

import { useCallback, useEffect, useState } from "react";
import Link from "next/link";
import { Activity, CloudOff, FlaskConical, Info, RefreshCw, Rocket } from "lucide-react";
import { errorMessage } from "@/lib/api";
import { getProjectRun, listProjectRuns, type ProjectRun, type RunSource } from "@/lib/data";
import { relativeTime } from "@/components/studio/agent-row";
import { EmptyState } from "@/components/studio/empty-state";
import { formatDuration } from "@/components/studio/run-row";
import { RateRun } from "@/components/studio/rate-run";
import { StatusChip } from "@/components/studio/status-chip";
import { Button, buttonVariants } from "@/components/ui/button";
import { Skeleton } from "@/components/ui/skeleton";
import { Sheet, SheetContent, SheetDescription, SheetHeader, SheetTitle } from "@/components/ui/sheet";
import { cn } from "@/lib/utils";

export const SOURCE_LABEL: Record<RunSource, string> = { deployed: "Deployed agent", test: "Test session" };
const EPHEMERAL = "Runs from a test session disappear when the session ends.";

const fullTime = (iso: string) =>
  new Date(iso).toLocaleString("en-US", { month: "short", day: "numeric", hour: "numeric", minute: "2-digit", second: "2-digit" });

export function runTokens(r: ProjectRun): number | null {
  return r.inputTokens == null && r.outputTokens == null ? null : (r.inputTokens ?? 0) + (r.outputTokens ?? 0);
}

function RunStatus({ status }: { status: string }) {
  return status === "succeeded" ? (
    <StatusChip status="completed" label="Succeeded" />
  ) : status === "failed" ? (
    <StatusChip status="failed" />
  ) : (
    <StatusChip status="waiting" label={status.charAt(0).toUpperCase() + status.slice(1)} />
  );
}

/** One line of a run: its input, then when, how long and how many tokens. */
export function RunLine({ run, onOpen }: { run: ProjectRun; onOpen?: (r: ProjectRun) => void }) {
  const tokens = runTokens(run);
  const meta = [
    relativeTime(run.createdAt),
    run.latencyMs != null ? formatDuration(run.latencyMs) : null,
    tokens != null ? `${tokens.toLocaleString("en-US")} tokens` : null,
  ].filter(Boolean);
  const body = (
    <>
      <span className="min-w-0 flex-1 basis-48">
        <span className="block truncate text-[15px] font-medium text-text">{run.input || "(empty input)"}</span>
        <span className="block text-[13px] text-muted">
          <time dateTime={run.createdAt} title={fullTime(run.createdAt)}>
            {meta[0]}
          </time>
          {meta.slice(1).map((m) => ` · ${m}`)}
        </span>
      </span>
      <RunStatus status={run.status} />
    </>
  );
  const cls = "flex w-full flex-wrap items-center gap-x-3 gap-y-2 px-4 py-3 text-left";
  return (
    <li>
      {onOpen ? (
        <button
          type="button"
          onClick={() => onOpen(run)}
          className={cn(cls, "outline-none hover:bg-surface-muted focus-visible:ring-2 focus-visible:ring-primary focus-visible:ring-inset")}
        >
          {body}
        </button>
      ) : (
        <div className={cls}>{body}</div>
      )}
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

function Block({ text }: { text: string }) {
  return (
    <pre className="max-h-80 overflow-auto rounded-input border border-border bg-surface-muted p-3 font-sans text-[14px] leading-6 break-words whitespace-pre-wrap text-text" tabIndex={0}>
      {text}
    </pre>
  );
}

/** The side panel with one run in full (the list's fields are truncated). */
function RunDetail({ projectId, run, onClose }: { projectId: string; run: ProjectRun | null; onClose: () => void }) {
  const [full, setFull] = useState<{ id: string; run: ProjectRun } | null>(null);
  const [error, setError] = useState<{ id: string; message: string } | null>(null);
  const [last, setLast] = useState<ProjectRun | null>(null);
  if (run && run !== last) {
    // A different run: drop the previous one's detail and error (and keep it for the close animation).
    setLast(run);
    setFull(null);
    setError(null);
  }
  useEffect(() => {
    if (!run) return;
    let live = true;
    getProjectRun(projectId, run.id).then(
      (r) => live && setFull({ id: run.id, run: r }),
      (e) => live && setError({ id: run.id, message: errorMessage(e, "Couldn't load the full run.") }),
    );
    return () => {
      live = false;
    };
  }, [projectId, run]);
  const current = run ?? last;
  const shown = current && full?.id === current.id ? full.run : current;
  const failedToLoad = current && error?.id === current.id ? error.message : null;
  const tokens = shown ? runTokens(shown) : null;
  return (
    <Sheet open={!!run} onOpenChange={(o) => !o && onClose()}>
      <SheetContent side="right" className="w-full gap-0 overflow-y-auto sm:max-w-lg">
        <SheetHeader className="border-b border-border p-5">
          <SheetTitle className="text-xl font-semibold text-text">Run details</SheetTitle>
          <SheetDescription>{shown ? fullTime(shown.createdAt) : ""}</SheetDescription>
        </SheetHeader>
        {shown ? (
          <div className="flex flex-col gap-5 p-5">
            <dl className="flex flex-col gap-5">
              <Field label="Status">
                <RunStatus status={shown.status} />
              </Field>
              <Field label="Input">
                <Block text={shown.input} />
              </Field>
              {shown.output != null ? (
                <Field label="Reply">
                  <Block text={shown.output} />
                </Field>
              ) : null}
              {shown.error ? <Field label="Error">{shown.error}</Field> : null}
            </dl>
            {shown.status === "succeeded" ? <RateRun key={shown.id} projectId={projectId} runId={shown.id} from="activity" /> : null}
            <dl className="grid grid-cols-2 gap-5">
              {shown.model ? <Field label="Model">{shown.model}</Field> : null}
              {shown.latencyMs != null ? <Field label="Time">{formatDuration(shown.latencyMs)}</Field> : null}
              {tokens != null ? (
                <Field label="Tokens">
                  {(shown.inputTokens ?? 0).toLocaleString("en-US")} in · {(shown.outputTokens ?? 0).toLocaleString("en-US")} out
                </Field>
              ) : null}
              {shown.conversationId ? (
                <Field label="Conversation">
                  <span className="font-mono text-[13px] break-all">{shown.conversationId}</span>
                </Field>
              ) : null}
            </dl>
            {failedToLoad ? (
              <Note>
                {failedToLoad} Showing the run as the list has it{shown.truncated ? "; long fields are cut short" : ""}.
              </Note>
            ) : shown.truncated ? (
              <Note>Some fields are long and were cut short.</Note>
            ) : null}
          </div>
        ) : null}
      </SheetContent>
    </Sheet>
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

/** A real agent's runs, from its own history: deployed copy first, else its test session. */
export function ProjectActivity({ projectId }: { projectId: string }) {
  const [source, setSource] = useState<RunSource | null | undefined>(undefined);
  const [runs, setRuns] = useState<ProjectRun[]>([]);
  const [cursor, setCursor] = useState<string | null>(null);
  const [failed, setFailed] = useState<string | null>(null);
  const [unreadable, setUnreadable] = useState<string | null>(null);
  const [loadingMore, setLoadingMore] = useState(false);
  const [moreError, setMoreError] = useState<string | null>(null);
  const [open, setOpen] = useState<ProjectRun | null>(null);
  const [attempt, setAttempt] = useState(0);

  useEffect(() => {
    let live = true;
    listProjectRuns(projectId).then(
      (p) => {
        if (!live) return;
        setSource(p.source);
        setRuns(p.runs);
        setCursor(p.nextCursor);
        setUnreadable(p.error ?? null);
        setFailed(null);
      },
      (e) => live && setFailed(errorMessage(e, "Check your connection and try again.")),
    );
    return () => {
      live = false;
    };
  }, [projectId, attempt]);

  const refresh = useCallback(() => setAttempt((n) => n + 1), []);

  async function more() {
    if (!cursor || loadingMore) return;
    setLoadingMore(true);
    setMoreError(null);
    try {
      const p = await listProjectRuns(projectId, { cursor });
      setRuns((all) => [...all, ...p.runs.filter((r) => !all.some((x) => x.id === r.id))]);
      setCursor(p.nextCursor);
    } catch (e) {
      setMoreError(errorMessage(e, "Couldn't load more runs — try again."));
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

      {failed ? (
        <EmptyState
          icon={CloudOff}
          title="Can't load this agent's runs"
          body={failed}
          action={<Button onClick={refresh}>Retry</Button>}
        />
      ) : source === undefined ? (
        <div aria-busy="true" className="flex flex-col gap-3">
          {[0, 1, 2].map((n) => (
            <Skeleton key={n} className="h-[64px] rounded-card" />
          ))}
        </div>
      ) : source === null ? (
        <EmptyState
          icon={Activity}
          title="Deploy or start a test session to see runs."
          body={`Runs are kept by the running agent. ${EPHEMERAL}`}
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
          {unreadable && runs.length === 0 ? (
            <EmptyState icon={CloudOff} title={unreadable} body="The agent is running but didn't answer with its runs. Try again in a moment." action={<Button onClick={refresh}>Retry</Button>} />
          ) : runs.length === 0 ? (
            <EmptyState
              icon={Activity}
              title="No runs yet"
              body={
                source === "deployed"
                  ? "Call your agent's endpoints and each run appears here, with its input and reply."
                  : "Send your agent a message in the Test tab and the run appears here."
              }
            />
          ) : (
            <ul aria-label="Runs" className="divide-y divide-border overflow-hidden rounded-card border border-border bg-surface">
              {runs.map((r) => (
                <RunLine key={r.id} run={r} onOpen={setOpen} />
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
      <RunDetail projectId={projectId} run={open} onClose={() => setOpen(null)} />
    </section>
  );
}
