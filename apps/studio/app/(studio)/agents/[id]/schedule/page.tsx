"use client";

import { useEffect, useState } from "react";
import { CalendarClock, ChevronDown, Pause, Pencil, Play, Plus } from "lucide-react";
import { toast } from "sonner";
import { listActivity, listSchedules, type Run, type Schedule } from "@/lib/data";
import { useAgent } from "@/components/studio/agent-context";
import { EmptyState } from "@/components/studio/empty-state";
import { ScheduleForm, type ScheduleValues } from "@/components/studio/schedule-form";
import { StatusChip } from "@/components/studio/status-chip";
import { Button } from "@/components/ui/button";
import { Skeleton } from "@/components/ui/skeleton";
import { cn } from "@/lib/utils";

function when(iso: string | null, tz: string): string {
  if (!iso) return "Not scheduled";
  const text = new Intl.DateTimeFormat("en-GB", {
    timeZone: tz, weekday: "short", day: "numeric", month: "short", hour: "2-digit", minute: "2-digit", hour12: false,
  }).format(new Date(iso));
  return `${text} ${tz}`;
}

function ScheduleRow({
  s,
  runs,
  onToggle,
  onEdit,
}: {
  s: Schedule;
  runs: Run[];
  onToggle: () => void;
  onEdit: () => void;
}) {
  const [open, setOpen] = useState(false);
  const paused = s.status === "paused";
  const history = runs.filter((r) => r.kind === "schedule" && r.title === s.name);
  return (
    <li className="p-4">
      <div className="flex flex-wrap items-start gap-x-3 gap-y-3">
        <span className="flex size-10 shrink-0 items-center justify-center rounded-input bg-primary-soft text-primary">
          <CalendarClock className="size-5" aria-hidden="true" />
        </span>
        <div className="min-w-0 flex-1 basis-56">
          <p className="text-[15px] font-semibold text-text">{s.name}</p>
          <p className="text-[13px] text-muted">{s.summary}</p>
          <dl className="mt-2 grid gap-x-6 gap-y-1 text-[13px] sm:grid-cols-2">
            <div>
              <dt className="inline text-muted">Next run: </dt>
              <dd className="inline text-text">{paused ? "Paused" : when(s.nextRunAt, s.timezone)}</dd>
            </div>
            <div>
              <dt className="inline text-muted">Previous run: </dt>
              <dd className="inline text-text">{s.lastRunAt ? when(s.lastRunAt, s.timezone) : "Never"}</dd>
            </div>
          </dl>
        </div>
        <div className="flex flex-wrap items-center gap-2">
          <StatusChip status={paused ? "paused" : "active"} />
          <Button variant="secondary" size="sm" onClick={onToggle} aria-label={`${paused ? "Enable" : "Pause"} ${s.name}`}>
            {paused ? <Play aria-hidden="true" /> : <Pause aria-hidden="true" />}
            {paused ? "Enable" : "Pause"}
          </Button>
          <Button variant="secondary" size="sm" onClick={onEdit} aria-label={`Edit ${s.name}`}>
            <Pencil aria-hidden="true" /> Edit
          </Button>
        </div>
      </div>
      <Button
        variant="tertiary"
        size="sm"
        className="mt-2"
        aria-expanded={open}
        onClick={() => setOpen((o) => !o)}
      >
        History <ChevronDown aria-hidden="true" className={cn("transition-transform duration-150", open && "rotate-180")} />
      </Button>
      {open ? (
        <ul aria-label="Run history" className="mt-2 divide-y divide-border rounded-input border border-border">
          {history.length === 0 && !s.lastRunAt ? (
            <li className="px-3 py-2 text-[13px] text-muted">No runs yet.</li>
          ) : history.length === 0 ? (
            <li className="flex flex-wrap items-center justify-between gap-2 px-3 py-2 text-[13px]">
              <span className="text-text">{when(s.lastRunAt, s.timezone)}</span>
              <StatusChip status="completed" />
            </li>
          ) : (
            history.map((r) => (
              <li key={r.id} className="flex flex-wrap items-center justify-between gap-2 px-3 py-2 text-[13px]">
                <span className="text-text">{when(r.at, s.timezone)} · {r.detail}</span>
                <StatusChip status={r.status} />
              </li>
            ))
          )}
        </ul>
      ) : null}
    </li>
  );
}

export default function Page() {
  const { id } = useAgent();
  const [items, setItems] = useState<Schedule[] | null>(null);
  const [runs, setRuns] = useState<Run[]>([]);
  const [editing, setEditing] = useState<Schedule | null>(null);
  const [formOpen, setFormOpen] = useState(false);

  useEffect(() => {
    let live = true;
    Promise.all([listSchedules(id), listActivity(id)]).then(([s, r]) => {
      if (!live) return;
      setItems(s);
      setRuns(r);
    });
    return () => {
      live = false;
    };
  }, [id]);

  function openForm(s: Schedule | null) {
    setEditing(s);
    setFormOpen(true);
  }

  function save(v: ScheduleValues) {
    if (editing) {
      setItems((xs) => xs && xs.map((x) => (x.id === editing.id ? { ...x, ...v } : x)));
      toast("Schedule updated");
    } else {
      const next: Schedule = {
        id: `sch-new-${Date.now()}`,
        status: "active",
        nextRunAt: new Date(Date.now() + 60 * 60_000).toISOString(),
        lastRunAt: null,
        ...v,
      };
      setItems((xs) => [...(xs ?? []), next]);
      toast("Schedule created");
    }
  }

  const newButton = (
    <Button onClick={() => openForm(null)}>
      <Plus aria-hidden="true" /> New schedule
    </Button>
  );

  return (
    <section aria-labelledby="sch-h" className="flex flex-col gap-4">
      <div className="flex items-center justify-between gap-3">
        <h2 id="sch-h" className="text-xl font-semibold text-text">Schedules</h2>
        {items && items.length > 0 ? newButton : null}
      </div>
      {!items ? (
        <div aria-busy="true" className="flex flex-col gap-3">
          {[0, 1, 2].map((n) => <Skeleton key={n} className="h-[120px] rounded-card" />)}
        </div>
      ) : items.length === 0 ? (
        <EmptyState
          icon={CalendarClock}
          title="No schedules yet"
          body="Schedule the agent to run on its own, for example every weekday morning."
          action={newButton}
        />
      ) : (
        <ul aria-label="Schedules" className="divide-y divide-border rounded-card border border-border bg-surface">
          {items.map((s) => (
            <ScheduleRow
              key={s.id}
              s={s}
              runs={runs}
              onEdit={() => openForm(s)}
              onToggle={() =>
                setItems((xs) =>
                  xs && xs.map((x) =>
                    x.id === s.id
                      ? { ...x, status: x.status === "paused" ? "active" : "paused", nextRunAt: x.status === "paused" ? new Date(Date.now() + 3600_000).toISOString() : x.nextRunAt }
                      : x,
                  ),
                )
              }
            />
          ))}
        </ul>
      )}
      <ScheduleForm open={formOpen} onOpenChange={setFormOpen} schedule={editing} onSave={save} />
    </section>
  );
}
