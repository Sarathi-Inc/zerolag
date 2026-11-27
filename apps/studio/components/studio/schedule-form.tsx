"use client";

import { useState } from "react";
import type { Schedule } from "@/lib/data";
import { Button } from "@/components/ui/button";
import { Dialog, DialogContent, DialogDescription, DialogFooter, DialogHeader, DialogTitle } from "@/components/ui/dialog";
import { Input } from "@/components/ui/input";
import { Select, SelectContent, SelectItem, SelectTrigger, SelectValue } from "@/components/ui/select";
import { FieldError } from "@/components/studio/field-error";

const FREQUENCIES = ["Every day", "Every weekday", "Every Monday", "Every month"];
const FAILURES = ["Notify you", "Retry once, then notify you", "Retry twice, then notify you"];
const ZONES = ["UTC", "Asia/Kolkata", "Europe/London", "Europe/Berlin", "America/New_York", "America/Los_Angeles", "Asia/Singapore", "Australia/Sydney"];

export function browserTimezone(): string {
  try {
    return Intl.DateTimeFormat().resolvedOptions().timeZone || "UTC";
  } catch {
    return "UTC";
  }
}

export type ScheduleValues = Pick<Schedule, "name" | "summary" | "timezone" | "failureHandling">;

function parse(s: Schedule | null) {
  const m = s?.summary.match(/^(.*?) at (\d\d:\d\d)/);
  return { frequency: m?.[1] ?? "Every weekday", time: m?.[2] ?? "09:00" };
}

export function ScheduleForm({
  open,
  onOpenChange,
  schedule,
  onSave,
}: {
  open: boolean;
  onOpenChange: (open: boolean) => void;
  schedule: Schedule | null;
  onSave: (values: ScheduleValues) => void;
}) {
  return (
    <Dialog open={open} onOpenChange={onOpenChange}>
      <DialogContent className="sm:max-w-lg">
        <FormBody schedule={schedule} onSave={onSave} onClose={() => onOpenChange(false)} />
      </DialogContent>
    </Dialog>
  );
}

function FormBody({
  schedule,
  onSave,
  onClose,
}: {
  schedule: Schedule | null;
  onSave: (values: ScheduleValues) => void;
  onClose: () => void;
}) {
  const initial = parse(schedule);
  const [name, setName] = useState(schedule?.name ?? "");
  const [kind, setKind] = useState("recurring");
  const [frequency, setFrequency] = useState(initial.frequency);
  const [date, setDate] = useState("");
  const [time, setTime] = useState(initial.time);
  const [timezone, setTimezone] = useState(schedule?.timezone ?? browserTimezone());
  const [failure, setFailure] = useState(schedule?.failureHandling ?? FAILURES[1]);
  const [error, setError] = useState<string | null>(null);

  const zones = ZONES.includes(timezone) ? ZONES : [timezone, ...ZONES];
  const failures = FAILURES.includes(failure) ? FAILURES : [failure, ...FAILURES];
  const title = schedule ? "Edit schedule" : "New schedule";

  function submit() {
    if (!name.trim()) return setError("Enter a name");
    if (kind === "once" && !date) return setError("Pick a date");
    const when = kind === "once" ? `Once on ${date}` : frequency;
    onSave({ name: name.trim(), summary: `${when} at ${time} · ${timezone}`, timezone, failureHandling: failure });
    onClose();
  }

  return (
    <>
        <DialogHeader>
          <DialogTitle className="text-xl font-semibold">{title}</DialogTitle>
          <DialogDescription>Choose when the agent runs. Times use the timezone you pick.</DialogDescription>
        </DialogHeader>
        <form
          className="flex flex-col gap-4"
          onSubmit={(e) => {
            e.preventDefault();
            submit();
          }}
        >
          <div className="flex flex-col gap-1.5">
            <label htmlFor="sch-name" className="text-[13px] font-medium text-text">Name</label>
            <Input
              id="sch-name"
              value={name}
              onChange={(e) => setName(e.target.value)}
              aria-invalid={error ? true : undefined}
              aria-describedby={error ? "sch-error" : undefined}
            />
            {error ? <FieldError id="sch-error">{error}</FieldError> : null}
          </div>
          <div className="grid gap-4 sm:grid-cols-2">
            <div className="flex flex-col gap-1.5">
              <label id="sch-kind-l" className="text-[13px] font-medium text-text">Repeat</label>
              <Select value={kind} onValueChange={setKind}>
                <SelectTrigger aria-labelledby="sch-kind-l" className="w-full"><SelectValue /></SelectTrigger>
                <SelectContent>
                  <SelectItem value="recurring">Recurring</SelectItem>
                  <SelectItem value="once">One time</SelectItem>
                </SelectContent>
              </Select>
            </div>
            {kind === "recurring" ? (
              <div className="flex flex-col gap-1.5">
                <label id="sch-freq-l" className="text-[13px] font-medium text-text">Frequency</label>
                <Select value={frequency} onValueChange={setFrequency}>
                  <SelectTrigger aria-labelledby="sch-freq-l" className="w-full"><SelectValue /></SelectTrigger>
                  <SelectContent>
                    {FREQUENCIES.map((f) => <SelectItem key={f} value={f}>{f}</SelectItem>)}
                  </SelectContent>
                </Select>
              </div>
            ) : (
              <div className="flex flex-col gap-1.5">
                <label htmlFor="sch-date" className="text-[13px] font-medium text-text">Date</label>
                <Input id="sch-date" type="date" value={date} onChange={(e) => setDate(e.target.value)} />
              </div>
            )}
            <div className="flex flex-col gap-1.5">
              <label htmlFor="sch-time" className="text-[13px] font-medium text-text">Time</label>
              <Input id="sch-time" type="time" value={time} onChange={(e) => setTime(e.target.value)} />
            </div>
            <div className="flex flex-col gap-1.5">
              <label id="sch-tz-l" className="text-[13px] font-medium text-text">Timezone</label>
              <Select value={timezone} onValueChange={setTimezone}>
                <SelectTrigger aria-labelledby="sch-tz-l" className="w-full"><SelectValue /></SelectTrigger>
                <SelectContent>
                  {zones.map((z) => <SelectItem key={z} value={z}>{z}</SelectItem>)}
                </SelectContent>
              </Select>
            </div>
          </div>
          <div className="flex flex-col gap-1.5">
            <label id="sch-fail-l" className="text-[13px] font-medium text-text">If a run fails</label>
            <Select value={failure} onValueChange={setFailure}>
              <SelectTrigger aria-labelledby="sch-fail-l" className="w-full"><SelectValue /></SelectTrigger>
              <SelectContent>
                {failures.map((f) => <SelectItem key={f} value={f}>{f}</SelectItem>)}
              </SelectContent>
            </Select>
          </div>
          <DialogFooter>
            <Button type="button" variant="secondary" onClick={onClose}>Cancel</Button>
            <Button type="submit">Save schedule</Button>
          </DialogFooter>
        </form>
    </>
  );
}
