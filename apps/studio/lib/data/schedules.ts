import { SAMPLE_SCHEDULES } from "../sample/schedules";
import { useStudio } from "../store";
import { clone, delay } from "./delay";
import type { Schedule } from "./types";

const current = (agentId: string): Schedule[] => useStudio.getState().schedulesBy[agentId] ?? SAMPLE_SCHEDULES[agentId] ?? [];

export async function listSchedules(agentId: string): Promise<Schedule[]> {
  await delay();
  return clone(current(agentId));
}

export interface ScheduleParts {
  repeat: "once" | "recurring";
  frequency: string;
  date: string;
  time: string;
}

/** Structured fields of a schedule; sample records only carry a summary, so parse that. */
export function scheduleParts(s: Schedule | null): ScheduleParts {
  const m = s?.summary.match(/^(.*?) at (\d\d:\d\d)/);
  return {
    repeat: s?.repeat ?? "recurring",
    frequency: s?.frequency ?? (m && !m[1].startsWith("Once") ? m[1] : "Every weekday"),
    date: s?.date ?? "",
    time: s?.time ?? m?.[2] ?? "09:00",
  };
}

function offsetMs(utc: number, tz: string): number {
  const p = Object.fromEntries(
    new Intl.DateTimeFormat("en-US", {
      timeZone: tz, hourCycle: "h23", year: "numeric", month: "numeric", day: "numeric", hour: "numeric", minute: "numeric", second: "numeric",
    }).formatToParts(new Date(utc)).map((x) => [x.type, Number(x.value)]),
  );
  return Date.UTC(p.year, p.month - 1, p.day, p.hour, p.minute, p.second) - Math.floor(utc / 1000) * 1000;
}

/** Wall-clock date and time in a timezone to an ISO instant. */
function zonedToIso(date: string, time: string, tz: string): string {
  const [y, mo, d] = date.split("-").map(Number);
  const [h, mi] = time.split(":").map(Number);
  const guess = Date.UTC(y, mo - 1, d, h, mi);
  let t = guess - offsetMs(guess, tz);
  t = guess - offsetMs(t, tz);
  return new Date(t).toISOString();
}

/** The next time the schedule fires after now, or null when a one-time run is past. */
export function nextRun(parts: ScheduleParts, tz: string, now = Date.now()): string | null {
  if (parts.repeat === "once") {
    if (!parts.date) return null;
    const at = zonedToIso(parts.date, parts.time, tz);
    return new Date(at).getTime() > now ? at : null;
  }
  const today = new Intl.DateTimeFormat("en-CA", { timeZone: tz }).format(new Date(now));
  const [y, m, d] = today.split("-").map(Number);
  for (let i = 0; i < 40; i++) {
    const day = new Date(Date.UTC(y, m - 1, d + i));
    const dow = day.getUTCDay();
    const ok =
      parts.frequency === "Every weekday" ? dow >= 1 && dow <= 5
      : parts.frequency === "Every Monday" ? dow === 1
      : parts.frequency === "Every month" ? day.getUTCDate() === 1
      : true;
    if (!ok) continue;
    const at = zonedToIso(day.toISOString().slice(0, 10), parts.time, tz);
    if (new Date(at).getTime() > now) return at;
  }
  return null;
}

export type ScheduleInput = Pick<Schedule, "name" | "timezone" | "failureHandling"> & ScheduleParts;

function summarize(v: ScheduleInput): string {
  return `${v.repeat === "once" ? `Once on ${v.date}` : v.frequency} at ${v.time} · ${v.timezone}`;
}

/** Creates a schedule, or updates the one with `id` (and recomputes its next run). */
export async function saveSchedule(agentId: string, v: ScheduleInput, id?: string): Promise<Schedule> {
  await delay();
  const all = current(agentId);
  const old = id ? all.find((s) => s.id === id) : undefined;
  const paused = old?.status === "paused";
  const next: Schedule = {
    id: old?.id ?? `sch-new-${Date.now().toString(36)}`,
    name: v.name,
    summary: summarize(v),
    timezone: v.timezone,
    failureHandling: v.failureHandling,
    repeat: v.repeat,
    frequency: v.frequency,
    date: v.date,
    time: v.time,
    status: old?.status ?? "active",
    lastRunAt: old?.lastRunAt ?? null,
    nextRunAt: paused ? null : nextRun(v, v.timezone),
  };
  useStudio.getState().setSchedulesOf(agentId, old ? all.map((s) => (s.id === old.id ? next : s)) : [...all, next]);
  return clone(next);
}

export async function toggleSchedule(agentId: string, id: string): Promise<void> {
  await delay();
  const all = current(agentId);
  useStudio.getState().setSchedulesOf(
    agentId,
    all.map((s) => {
      if (s.id !== id) return s;
      if (s.status === "paused") return { ...s, status: "active", nextRunAt: nextRun(scheduleParts(s), s.timezone) };
      return { ...s, status: "paused", nextRunAt: null };
    }),
  );
}
