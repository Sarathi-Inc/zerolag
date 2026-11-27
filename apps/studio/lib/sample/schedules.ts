import type { Schedule } from "../data/types";
import { ago, inMinutes } from "./time";

export const SAMPLE_SCHEDULES: Record<string, Schedule[]> = {
  "customer-support-agent": [
    { id: "sch-1", name: "Morning backlog check", summary: "Every weekday at 09:00 (Asia/Kolkata)", timezone: "Asia/Kolkata", status: "active", nextRunAt: inMinutes(60 * 14), lastRunAt: ago(60 * 10), failureHandling: "Retry twice, then notify you" },
    { id: "sch-2", name: "Weekly summary", summary: "Every Monday at 08:00 (Asia/Kolkata)", timezone: "Asia/Kolkata", status: "active", nextRunAt: inMinutes(60 * 72), lastRunAt: ago(60 * 24 * 4), failureHandling: "Retry once, then notify you" },
    { id: "sch-3", name: "Refund queue review", summary: "Every day at 17:30 (Asia/Kolkata)", timezone: "Asia/Kolkata", status: "active", nextRunAt: inMinutes(60 * 6), lastRunAt: ago(60 * 18), failureHandling: "Notify you" },
  ],
  "daily-report-bot": [
    { id: "sch-4", name: "Daily report", summary: "Every day at 07:00 (UTC)", timezone: "UTC", status: "paused", nextRunAt: null, lastRunAt: ago(60 * 24 * 3), failureHandling: "Retry twice, then notify you" },
  ],
};
