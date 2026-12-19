"use client";

import { useCallback, useEffect, useState } from "react";
import { Play } from "lucide-react";
import { toast } from "sonner";
import { errorMessage } from "@/lib/api";
import type { EmployeePlan } from "@/lib/data";
import {
  NO_ROUTINES,
  OWNER_ROUTINES_NOTE,
  getEmployee,
  lastRunText,
  routineSchedule,
  runRoutine,
  setRoutineEnabled,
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
    <li className="flex flex-col gap-2 py-4 first:pt-0 last:pb-0">
      <div className="flex flex-col gap-3 sm:flex-row sm:items-start sm:justify-between">
        <div className="min-w-0">
          <h3 className="text-[15px] font-semibold text-text">{routine.name}</h3>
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
      {instructions ? <p className="text-[14px] whitespace-pre-line text-muted">{instructions}</p> : null}
      <p className="text-[13px] text-muted">
        <span className="font-medium text-text">Last run: </span>
        {lastRunText(routine)}
      </p>
    </li>
  );
}

/** Role's routines, from the employee's detail: each routine with its switch, Run now and last run.
 *  Its runs show in Work. */
export function RoutinesView({
  detail,
  plan,
  paused = detail.status === "paused",
  pending,
  onToggle,
  onRun,
}: {
  detail: Pick<EmployeeDetail, "status" | "routines">;
  plan?: EmployeePlan | null;
  /** the employee's status as the workspace knows it (it updates before the next poll) */
  paused?: boolean;
  pending: string | null;
  onToggle: (r: Routine, enabled: boolean) => void;
  onRun: (r: Routine) => void;
}) {
  const instructions = (r: Routine) => plan?.routines.find((p) => p.key === r.key)?.instructions;
  return (
    <div className="flex flex-col gap-3">
      {paused ? <p className="text-[14px] text-muted">{PAUSED_RUN_HINT}</p> : null}
      {detail.routines.length === 0 ? (
        <p className="text-muted">{NO_ROUTINES}</p>
      ) : (
        <ul aria-label="Routines" className="flex flex-col divide-y divide-border">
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
      {detail.routines.length ? <p className="text-[13px] text-muted">{OWNER_ROUTINES_NOTE}</p> : null}
    </div>
  );
}

/** Loads the employee and handles the switch and Run now. */
export function Routines({ employeeId, plan, paused }: { employeeId: string; plan?: EmployeePlan | null; paused?: boolean }) {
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
  if (!detail) return <Skeleton className="h-24 w-full" />;
  return (
    <RoutinesView
      detail={detail}
      plan={plan}
      paused={paused}
      pending={pending}
      onToggle={(r, on) => void toggle(r, on)}
      onRun={(r) => void run(r)}
    />
  );
}
