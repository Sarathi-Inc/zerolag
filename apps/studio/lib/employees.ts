import type { EmployeeRoutinePlan } from "@/lib/data";

// AI employees: a routine's timing in plain words. A cron line is never shown to people.

const DAYS = ["Sunday", "Monday", "Tuesday", "Wednesday", "Thursday", "Friday", "Saturday"];
const NUMBER = /^\d+$/;

function time(minute: string, hour: string): string | null {
  if (!NUMBER.test(minute) || !NUMBER.test(hour)) return null;
  const m = Number(minute);
  const h = Number(hour);
  if (m > 59 || h > 23) return null;
  return `${h}:${String(m).padStart(2, "0")}`;
}

function days(field: string): string | null {
  if (field === "1-5" || field === "MON-FRI") return "weekday";
  const parts = field.split(",");
  if (!parts.every((p) => NUMBER.test(p) && Number(p) <= 7)) return null;
  const names = parts.map((p) => DAYS[Number(p) % 7]);
  if (names.length === 1) return names[0];
  return `${names.slice(0, -1).join(", ")} and ${names[names.length - 1]}`;
}

function ordinal(n: number): string {
  const tens = n % 100;
  if (tens >= 11 && tens <= 13) return `${n}th`;
  return `${n}${{ 1: "st", 2: "nd", 3: "rd" }[n % 10] ?? "th"}`;
}

/** A 5-field cron line in plain words ("Every Monday at 8:00"), or "On a custom schedule". */
export function cronWords(cron: string): string {
  const fields = cron.trim().split(/\s+/);
  const custom = "On a custom schedule";
  if (fields.length !== 5) return custom;
  const [minute, hour, dom, month, dow] = fields;
  if (month !== "*") return custom;
  const every = /^\*\/(\d+)$/.exec(minute);
  if (every && hour === "*" && dom === "*" && dow === "*") return `Every ${Number(every[1])} minutes`;
  if (NUMBER.test(minute) && hour === "*" && dom === "*" && dow === "*") return "Every hour";
  const at = time(minute, hour);
  if (!at) return custom;
  if (dom === "*" && dow === "*") return `Every day at ${at}`;
  if (dom === "*") {
    const d = days(dow);
    return d ? `Every ${d} at ${at}` : custom;
  }
  if (dow === "*" && NUMBER.test(dom) && Number(dom) >= 1 && Number(dom) <= 31)
    return `On the ${ordinal(Number(dom))} of every month at ${at}`;
  return custom;
}

/** When a routine runs, in plain words, with its time zone for a schedule. */
export function routineWhen(routine: Pick<EmployeeRoutinePlan, "kind" | "cron" | "timezone">): string {
  if (routine.kind === "new_mail") return "Whenever a new email arrives";
  const words = cronWords(routine.cron ?? "");
  return routine.timezone && routine.timezone !== "UTC" ? `${words} (${routine.timezone} time)` : `${words} (UTC)`;
}
