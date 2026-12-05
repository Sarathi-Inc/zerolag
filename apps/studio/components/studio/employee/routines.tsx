"use client";

import { useCallback, useEffect, useState } from "react";
import Link from "next/link";
import { Play } from "lucide-react";
import { toast } from "sonner";
import { errorMessage } from "@/lib/api";
import type { EmployeePlan } from "@/lib/data";
import {
  NO_ROUTINES,
  NO_RUNS,
  getEmployee,
  lastRunText,
  routineSchedule,
  runHref,
  runRoutine,
  runWords,
  setRoutineEnabled,
  whenWords,
  type EmployeeDetail,
  type Routine,
} from "@/lib/employees";
import { Button } from "@/components/ui/button";
import { Skeleton } from "@/components/ui/skeleton";
import { Switch } from "@/components/ui/switch";

export const PAUSED_RUN_HINT = "Resume this agent to run its routines.";

export function RoutineCard({
  routine,
  instructions,
  paused,
  pending,
  onToggle,
  onRun,
}: {
  routine: Routine;
  instructions?: string;
  paused: boolean;
  /** an action on this routine is in flight */
  pending: boolean;
  onToggle: (enabled: boolean) => void;
  onRun: () => void;
}) {
  const switchId = `routine-on-${routine.key}`;
  return (
    <li className="flex flex-col gap-3 rounded-card border border-border bg-surface p-5">
      <div className="flex flex-col gap-3 sm:flex-row sm:items-start sm:justify-between">
        <div className="min-w-0">
          <h3 className="text-[17px] font-semibold text-text">{routine.name}</h3>
          <p className="mt-0.5 text-[14px] text-muted">{routineSchedule(routine)}</p>
        </div>
        <div className="flex shrink-0 items-center gap-4">
          <label htmlFor={switchId} className="flex items-center gap-2 text-[14px] text-text">
            <Switch
              id={switchId}
              checked={routine.enabled}
              disabled={pending}
              onCheckedChange={(on) => onToggle(on)}
              aria-label={routine.name}
            />
            {routine.enabled ? "On" : "Off"}
          </label>
          <Button variant="secondary" size="sm" disabled={pending || paused} onClick={onRun} title={paused ? PAUSED_RUN_HINT : undefined}>
            <Play aria-hidden="true" /> Run now
          </Button>
        </div>
      </div>
      {instructions ? <p className="text-[15px] whitespace-pre-line text-text">{instructions}</p> : null}
      <p className="text-[13px] text-muted">
        <span className="font-medium text-text">Last run: </span>
        {lastRunText(routine)}
      </p>
    </li>
  );
}

export function RunList({ projectId, runs }: { projectId: string; runs: EmployeeDetail["runs"] }) {
  if (runs.length === 0) return <p className="rounded-card border border-border bg-surface p-5 text-[15px] text-muted">{NO_RUNS}</p>;
  return (
    <ul aria-label="Recent runs" className="divide-y divide-border overflow-hidden rounded-card border border-border bg-surface">
      {runs.map((r) => (
        <li key={r.job_id}>
          <Link
            href={runHref(projectId, r)}
            className="flex items-center gap-3 px-4 py-3 hover:bg-surface-muted focus-visible:ring-2 focus-visible:ring-primary focus-visible:outline-none focus-visible:ring-inset"
          >
            <span className="min-w-0 flex-1">
              <span className="block truncate text-[15px] font-medium text-text">{r.routine_name}</span>
              <span className="block truncate text-[13px] text-muted">
                {whenWords(r.started_at)}
                {r.error ? ` · ${r.error}` : ""}
              </span>
            </span>
            <span className="shrink-0 text-[13px] text-muted">{runWords(r.status)}</span>
          </Link>
        </li>
      ))}
    </ul>
  );
}

/** The Routines tab, from the employee's detail: each routine with its switch and Run now, then the last 20 runs. */
export function RoutinesView({
  projectId,
  detail,
  plan,
  pending,
  onToggle,
  onRun,
}: {
  projectId: string;
  detail: EmployeeDetail;
  plan?: EmployeePlan | null;
  pending: string | null;
  onToggle: (r: Routine, enabled: boolean) => void;
  onRun: (r: Routine) => void;
}) {
  const paused = detail.status === "paused";
  const instructions = (r: Routine) => plan?.routines.find((p) => p.key === r.key)?.instructions;
  return (
    <div className="flex flex-col gap-10">
      <section aria-labelledby="routines-h" className="flex flex-col gap-4">
        <h2 id="routines-h" className="text-xl font-semibold text-text">
          Routines
        </h2>
        {paused ? <p className="text-[14px] text-muted">{PAUSED_RUN_HINT}</p> : null}
        {detail.routines.length === 0 ? (
          <p className="rounded-card border border-border bg-surface p-5 text-[15px] text-muted">{NO_ROUTINES}</p>
        ) : (
          <ul className="flex flex-col gap-3">
            {detail.routines.map((r) => (
              <RoutineCard
                key={r.id}
                routine={r}
                instructions={instructions(r)}
                paused={paused}
                pending={pending === r.id}
                onToggle={(on) => onToggle(r, on)}
                onRun={() => onRun(r)}
              />
            ))}
          </ul>
        )}
      </section>
      <section aria-labelledby="runs-h" className="flex flex-col gap-4">
        <h2 id="runs-h" className="text-xl font-semibold text-text">
          Recent runs
        </h2>
        <RunList projectId={projectId} runs={detail.runs} />
      </section>
    </div>
  );
}

/** Loads the employee and handles the switch and Run now. */
export function Routines({ projectId, employeeId, plan }: { projectId: string; employeeId: string; plan?: EmployeePlan | null }) {
  const [detail, setDetail] = useState<EmployeeDetail | null>(null);
  const [error, setError] = useState<string | null>(null);
  const [pending, setPending] = useState<string | null>(null);

  const load = useCallback(
    () =>
      getEmployee(employeeId).then(
        (d) => {
          setDetail(d);
          setError(null);
        },
        (e) => setError(errorMessage(e, "Couldn't load the routines — try again.")),
      ),
    [employeeId],
  );
  useEffect(() => {
    void load();
    const t = window.setInterval(() => void load(), 15_000);
    return () => window.clearInterval(t);
  }, [load]);

  async function toggle(r: Routine, enabled: boolean) {
    setPending(r.id);
    try {
      const next = await setRoutineEnabled(r.id, enabled);
      setDetail((d) => (d ? { ...d, routines: d.routines.map((x) => (x.id === r.id ? next : x)) } : d));
      toast(enabled ? `${r.name} is on` : `${r.name} is off. It won't run until you turn it on.`);
    } catch (e) {
      toast(errorMessage(e, "Couldn't change that — try again."));
    } finally {
      setPending(null);
    }
  }
  async function run(r: Routine) {
    setPending(r.id);
    try {
      const out = await runRoutine(r.id);
      toast(out.outcome);
      await load();
    } catch (e) {
      toast(errorMessage(e, "Couldn't run that — try again."));
    } finally {
      setPending(null);
    }
  }

  if (error && !detail)
    return (
      <p role="alert" className="text-[15px] text-danger">
        {error}
      </p>
    );
  if (!detail) return <Skeleton className="h-60 rounded-card" />;
  return (
    <RoutinesView
      projectId={projectId}
      detail={detail}
      plan={plan}
      pending={pending}
      onToggle={(r, on) => void toggle(r, on)}
      onRun={(r) => void run(r)}
    />
  );
}
