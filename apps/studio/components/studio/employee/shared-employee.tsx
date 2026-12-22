"use client";

import { Suspense, useCallback, useEffect, useState, type ReactNode } from "react";
import Link from "next/link";
import { useSearchParams } from "next/navigation";
import { toast } from "sonner";
import { ApiError, errorMessage } from "@/lib/api";
import {
  NEW_CONVERSATION_CONFIRM,
  NO_ROUTINES,
  RUN_FOR_ME,
  SHARED_AWAY,
  getEmployee,
  getMyThread,
  lastRunText,
  newConversation,
  pausedBannerText,
  routineSchedule,
  runWords,
  setMyRoutine,
  sharedBanner,
  whenWords,
  type EmployeeDetail,
  type Routine,
  type RoutineRun,
} from "@/lib/employees";
import { Button } from "@/components/ui/button";
import { Switch } from "@/components/ui/switch";
import { BackToAgents } from "@/components/studio/agent-header";
import { Avatar, EmployeeBadge } from "@/components/studio/agent-row";
import { ConfirmDialog } from "@/components/studio/confirm-dialog";
import { StatusChip } from "@/components/studio/status-chip";
import { ThreadView } from "@/components/studio/employee/employee-chat";
import { MakeCopyButton } from "@/components/studio/make-copy";

/** How often the person's view of it (routines, runs, still shared) is read again. */
const POLL_MS = 15_000;

const threadHref = (projectId: string, threadId: string) =>
  `/agents/${projectId}?${new URLSearchParams({ thread: threadId }).toString()}`;

/** The page of an AI employee shared with the person for use: who shared it and that it works in
 *  their own apps, then their chat (`chat`) and their routines and runs (`side`). No tabs: its
 *  role, learning and sharing are the owner's. */
export function SharedEmployeeFrame({
  detail,
  chat,
  side,
  projectId,
}: {
  detail: EmployeeDetail;
  chat: ReactNode;
  side: ReactNode;
  /** offers Make a copy (the person's own copy of it) */
  projectId?: string;
}) {
  const paused = detail.status === "paused";
  return (
    <div className="flex flex-col gap-6">
      <header className="flex min-w-0 items-start gap-3">
        <BackToAgents />
        <Avatar name={detail.name} tone="employee" size="lg" />
        <div className="min-w-0 flex-1">
          <div className="flex min-w-0 flex-wrap items-center gap-3">
            <h1 className="min-w-0 truncate text-2xl leading-9 font-semibold text-text md:text-[28px]">{detail.name}</h1>
            <EmployeeBadge />
            <StatusChip status={paused ? "paused" : "active"} />
          </div>
          <p className="mt-1 text-[14px] text-muted">{sharedBanner(detail.owner_email ?? "")}</p>
        </div>
        {projectId ? <MakeCopyButton projectId={projectId} /> : null}
      </header>
      {paused ? (
        <p role="status" className="rounded-card border border-border bg-surface-muted px-4 py-3 text-[15px] text-text">
          {pausedBannerText(true)}
        </p>
      ) : null}
      <div className="flex flex-col gap-6 lg:flex-row">
        <div className="flex min-w-0 flex-1 flex-col gap-3">{chat}</div>
        {side ? <aside className="flex w-full shrink-0 flex-col gap-6 lg:w-72">{side}</aside> : null}
      </div>
    </div>
  );
}

/** The share it was used through was withdrawn: nothing of it shows any more. */
export function WithdrawnView() {
  return (
    <div className="flex items-start gap-3">
      <BackToAgents />
      <p role="status" className="rounded-card border border-border bg-surface-muted px-4 py-3 text-[15px] text-text">
        {SHARED_AWAY}
      </p>
    </div>
  );
}

/** Its routines, each off until the person turns it on for themselves (it then runs in their
 *  apps); a routine that ran links to its results. */
export function SharedRoutinesView({
  projectId = "",
  routines,
  pending,
  onToggle,
}: {
  projectId?: string;
  routines: Routine[];
  /** the routine (key) whose switch is changing */
  pending: string | null;
  onToggle: (r: Routine, enabled: boolean) => void;
}) {
  return (
    <section aria-labelledby="my-routines-h" className="flex flex-col gap-3">
      <h2 id="my-routines-h" className="text-[15px] font-semibold text-text">
        Routines
      </h2>
      {routines.length === 0 ? (
        <p className="text-[14px] text-muted">{NO_ROUTINES}</p>
      ) : (
        <ul aria-label="Routines" className="flex flex-col divide-y divide-border rounded-card border border-border bg-surface">
          {routines.map((r) => {
            const id = `run-for-me-${r.key}`;
            return (
              <li key={r.key} className="flex flex-col gap-1.5 px-4 py-3">
                <h3 className="text-[14.5px] font-semibold text-text">{r.name}</h3>
                <p className="text-[13px] text-muted">{routineSchedule(r)}</p>
                <label htmlFor={id} className="flex items-center gap-2 text-[14px] text-text">
                  <Switch id={id} checked={r.enabled} disabled={pending === r.key} onCheckedChange={(on) => onToggle(r, on)} />
                  {RUN_FOR_ME}
                </label>
                <p className="text-[13px] text-muted">
                  <span className="font-medium text-text">Last run: </span>
                  {lastRunText(r)}
                </p>
                {r.thread_id && projectId ? (
                  <Link href={threadHref(projectId, r.thread_id)} className="text-[13px] font-medium text-primary hover:underline">
                    See its results
                  </Link>
                ) : null}
              </li>
            );
          })}
        </ul>
      )}
    </section>
  );
}

/** The person's own runs of it, newest first. */
export function SharedRunsView({ projectId, runs }: { projectId: string; runs: RoutineRun[] }) {
  if (runs.length === 0) return null;
  return (
    <section aria-labelledby="my-runs-h" className="flex flex-col gap-3">
      <h2 id="my-runs-h" className="text-[15px] font-semibold text-text">
        Your runs
      </h2>
      <ul aria-label="Your runs" className="flex flex-col divide-y divide-border rounded-card border border-border bg-surface">
        {runs.map((run) => (
          <li key={run.job_id}>
            <Link href={threadHref(projectId, run.thread_id)} className="flex flex-col px-4 py-2.5 hover:bg-surface-muted/60">
              <span className="truncate text-[14px] text-text">{run.routine_name}</span>
              <span className="text-[12.5px] text-ink-3">{`${runWords(run.status)} · ${whenWords(run.started_at)}`}</span>
            </Link>
          </li>
        ))}
      </ul>
    </section>
  );
}

function SharedEmployeeLive({ projectId, initial, bare = false }: { projectId: string; initial: EmployeeDetail; bare?: boolean }) {
  const params = useSearchParams();
  const [detail, setDetail] = useState(initial);
  const [away, setAway] = useState(false);
  const [chatId, setChatId] = useState<string | null>(null);
  const [chatError, setChatError] = useState<string | null>(null);
  const [pending, setPending] = useState<string | null>(null);
  const [asking, setAsking] = useState(false);

  const gone = useCallback((e: unknown) => {
    if (e instanceof ApiError && (e.status === 409 || e.status === 404)) setAway(true);
  }, []);

  useEffect(() => {
    let live = true;
    getMyThread(projectId).then(
      (t) => live && setChatId(t.id),
      (e) => {
        if (!live) return;
        gone(e);
        setChatError(errorMessage(e, "Your conversation couldn't load."));
      },
    );
    const t = window.setInterval(() => {
      getEmployee(projectId).then(
        (d) => live && setDetail(d),
        (e) => live && gone(e),
      );
    }, POLL_MS);
    return () => {
      live = false;
      window.clearInterval(t);
    };
  }, [projectId, gone]);

  async function toggle(r: Routine, enabled: boolean) {
    setPending(r.key);
    try {
      const next = await setMyRoutine(projectId, r.key, enabled);
      setDetail((d) => ({ ...d, routines: d.routines.map((x) => (x.key === r.key ? next : x)) }));
      toast(enabled ? `${r.name} runs for you now` : `${r.name} is off for you`);
    } catch (e) {
      gone(e);
      toast(errorMessage(e, "Couldn't change that — try again."));
    } finally {
      setPending(null);
    }
  }

  if (away) return <WithdrawnView />;

  // A run's or routine's thread opens read-only; anything else shows the person's chat.
  const asked = params.get("thread");
  const known = new Set([...detail.routines.map((r) => r.thread_id), ...detail.runs.map((r) => r.thread_id)]);
  const other = asked && asked !== chatId && known.has(asked) ? asked : null;

  const chat = other ? (
    <>
      <div>
        <Button variant="secondary" size="sm" asChild>
          <Link href={`/agents/${projectId}`}>Back to your chat</Link>
        </Button>
      </div>
      <ThreadView key={other} projectId={projectId} threadId={other} isChat={false} at={params.get("at")} outside={false} shared />
    </>
  ) : chatId ? (
    <>
      <div className="flex justify-end">
        <Button variant="secondary" size="sm" onClick={() => setAsking(true)}>
          New conversation
        </Button>
      </div>
      <ThreadView key={chatId} projectId={projectId} threadId={chatId} isChat at={null} outside={false} shared />
    </>
  ) : chatError ? (
    <p role="alert" className="text-[15px] text-danger">
      {chatError}
    </p>
  ) : (
    <p role="status" className="text-[15px] text-muted">
      Loading your conversation…
    </p>
  );

  const side = (
    <>
      <SharedRoutinesView projectId={projectId} routines={detail.routines} pending={pending} onToggle={(r, on) => void toggle(r, on)} />
      <SharedRunsView projectId={projectId} runs={detail.runs} />
    </>
  );
  return (
    <>
      {bare ? (
        // inside a co-editor's workspace: its header and tabs are already around this
        <div className="flex flex-col gap-6 lg:flex-row">
          <div className="flex min-w-0 flex-1 flex-col gap-3">{chat}</div>
          <aside className="flex w-full shrink-0 flex-col gap-6 lg:w-72">{side}</aside>
        </div>
      ) : (
        <SharedEmployeeFrame detail={detail} chat={chat} side={side} projectId={projectId} />
      )}
      <ConfirmDialog
        open={asking}
        onOpenChange={setAsking}
        title="New conversation"
        description={NEW_CONVERSATION_CONFIRM}
        confirmLabel="Start new conversation"
        onConfirm={async () => {
          try {
            setChatId(await newConversation(projectId));
          } catch (e) {
            gone(e);
            // the API's sentence (for example, a job is still running) is the message
            toast(errorMessage(e));
          }
          setAsking(false);
        }}
      />
    </>
  );
}

/** An AI employee shared with the person for use (their own chat, routines and runs), or the
 *  note that it isn't shared with them any more. */
export function SharedEmployee({ projectId, initial }: { projectId: string; initial: EmployeeDetail | null }) {
  if (!initial) return <WithdrawnView />;
  return (
    <Suspense>
      <SharedEmployeeLive projectId={projectId} initial={initial} />
    </Suspense>
  );
}

/** A co-editor's Work tab: their own conversation and routines as themselves (the person view of
 *  the AI employee), inside the workspace they already have. */
export function PersonChat({ projectId }: { projectId: string }) {
  const [detail, setDetail] = useState<EmployeeDetail | null>(null);
  const [failed, setFailed] = useState<string | null>(null);
  useEffect(() => {
    let live = true;
    getEmployee(projectId).then(
      (d) => live && setDetail(d),
      (e) => live && setFailed(errorMessage(e, "Your conversation couldn't load.")),
    );
    return () => {
      live = false;
    };
  }, [projectId]);
  if (failed)
    return (
      <p role="alert" className="text-[15px] text-danger">
        {failed}
      </p>
    );
  if (!detail)
    return (
      <p role="status" className="text-[15px] text-muted">
        Loading your conversation…
      </p>
    );
  return (
    <Suspense>
      <SharedEmployeeLive projectId={projectId} initial={detail} bare />
    </Suspense>
  );
}
