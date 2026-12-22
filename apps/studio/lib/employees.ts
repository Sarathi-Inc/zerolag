import type { EmployeeRoutinePlan } from "@/lib/data";
import { ApiError, api } from "./api";
import type { JobStatus, Msg, Thread } from "./assistant";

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

// --- The employee workspace (Studio's /api/employees client) -----------------------------------

export type EmployeeStatus = "active" | "paused";

/** A row of GET /api/employees. `agent_id` is the employee's project id. Ids are never shown. */
export interface EmployeeSummary {
  id: string;
  agent_id: string;
  name: string;
  status: EmployeeStatus;
  chat_thread_id: string | null;
  busy: boolean;
  /** when it last finished a job (done or failed); null before its first */
  last_result_at?: string | null;
  /** a team lead's members (its active plan's team, gone ones left out); null when it leads none */
  team?: { members: TeamMember[] } | null;
  /** how many agents its Can ask list names */
  can_ask_count?: number;
}

/** One member of a lead's team: an AI employee (ready = active) or an agent (ready = deployed). */
export interface TeamMember {
  project_id: string;
  name: string;
  kind: "employee" | "agent";
  ready: boolean;
}

export interface Routine {
  id: string;
  key: string;
  name: string;
  kind: "schedule" | "new_mail";
  enabled: boolean;
  next_run_at: string | null;
  last_run_at: string | null;
  /** a plain sentence from the API ("Started a run.", "No new mail.") */
  last_outcome: string | null;
  last_job_id: string | null;
  thread_id: string | null;
  /** a schedule's cron line: only ever put into words */
  cron?: string | null;
  timezone?: string | null;
  /** a new-mail routine's check interval */
  check_every_minutes?: number;
}

export interface RoutineRun {
  job_id: string;
  /** null for a task from outside */
  routine_id: string | null;
  /** a routine's name, "From outside · <key name>", or "Asked by <agent>" */
  routine_name: string;
  /** a task from outside Zerolag: its thread opens with `outsideHref` */
  outside?: boolean;
  /** an outside task's or a hand-off's first words */
  title?: string;
  /** another agent asked for this run: who, and the task it started from */
  handoff?: { from: string; root_job_id: string | null };
  thread_id: string;
  status: JobStatus;
  steps: number;
  spent_usd: string;
  started_at: string | null;
  ended_at: string | null;
  error?: string;
}

export interface EmployeeDetail extends EmployeeSummary {
  /** the owner's, or a person's it is shared with for use (their own thread, routines and runs) */
  access?: "owner" | "use" | "edit";
  owner_email?: string | null;
  routines: Routine[];
  /** the last 20 runs (routines' and outside tasks'), newest first */
  runs: RoutineRun[];
}

const E = "/api/employees";

export const listEmployees = () => api<{ employees: EmployeeSummary[] }>(E).then((r) => r.employees);
export const getEmployee = (id: string) => api<EmployeeDetail>(`${E}/${id}`);
export const pauseEmployee = (id: string) => api<EmployeeSummary>(`${E}/${id}/pause`, { method: "POST" });
export const resumeEmployee = (id: string) => api<EmployeeSummary>(`${E}/${id}/resume`, { method: "POST" });
export const runRoutine = (routineId: string) =>
  api<{ job_id: string | null; outcome: string }>(`${E}/routines/${routineId}/run`, { method: "POST" });
export const setRoutineEnabled = (routineId: string, enabled: boolean) =>
  api<Routine>(`${E}/routines/${routineId}/enabled`, { method: "POST", body: { enabled } });

/** Starts a fresh chat thread for the employee; the new thread's id. */
export const newConversation = (id: string) =>
  api<{ id: string }>(`${E}/${id}/thread/new`, { method: "POST" }).then((r) => r.id);
export const NEW_CONVERSATION_CONFIRM =
  "Start a new conversation? The current one is kept for search but no longer shown here.";

// --- Helper mode: a collaborator tests a shared AI employee in their own conversation --------

/** GET /{project id}/helper-thread: the collaborator's own conversation (made on first open). */
export type HelperThread = Thread & { threadId: string };

/** A row of GET /{project id}/helper-threads (the owner only), newest first. */
export interface HelperThreadRow {
  threadId: string;
  helperEmail: string;
  updatedAt: string;
  /** ended with New conversation, or the collaborator left */
  archived: boolean;
}

const P = (projectId: string) => `${E}/${encodeURIComponent(projectId)}`;
export const getHelperThread = (projectId: string) => api<HelperThread>(`${P(projectId)}/helper-thread`);
/** Ends the collaborator's conversation and starts a new one; the new thread's id. */
export const newHelperConversation = (projectId: string) =>
  api<{ id: string }>(`${P(projectId)}/helper-thread/new`, { method: "POST" }).then((r) => r.id);
export const listHelperThreads = (projectId: string) => api<HelperThreadRow[]>(`${P(projectId)}/helper-threads`);

export const HELPER_CHAT_NOTE =
  "This is your own test conversation. It doesn't remember the owner here, and anything in the owner's apps waits for their approval.";
export const HELPER_THREAD_NOTE = "This is a collaborator's test conversation. Only they can write in it.";
export const HELPER_NEW_CONFIRM = "Start a new conversation? This one ends, and the owner can still read it.";
/** What a collaborator sees on an approval in their conversation (they can't open the owner's). */
export const OWNER_APPROVES = "Waiting for the owner to approve.";

// --- Using an AI employee shared with you (Level 10) -----------------------------------------

export const sharedBanner = (ownerEmail: string) =>
  `Shared by ${ownerEmail}. It works in your apps, with your approvals and your memory.`;
export const SHARED_AWAY = "This AI employee isn't shared with you any more.";
export const RUN_FOR_ME = "Run this for me";
/** On the owner's routine settings. */
export const OWNER_ROUTINES_NOTE = "People you've shared this with turn routines on for themselves.";

/** What a person who may only use a shared AI employee opens: their own view of it, or the note
 *  that it isn't shared with them any more. */
export type SharedUse = { state: "use"; detail: EmployeeDetail } | { state: "withdrawn" };

/** The shared-for-use view of a project the person can't open as its owner or a collaborator;
 *  null when it isn't shared with them at all. */
export async function loadSharedUse(projectId: string): Promise<SharedUse | null> {
  try {
    const detail = await getEmployee(projectId);
    return detail.access === "use" ? { state: "use", detail } : null;
  } catch (e) {
    if (e instanceof ApiError && e.status === 409) return { state: "withdrawn" };
    if (e instanceof ApiError && e.status === 404) return null;
    throw e;
  }
}

/** The person's own chat thread with a shared AI employee (made on first open). */
export const getMyThread = (projectId: string) => api<Thread>(`${P(projectId)}/thread`);
/** Turns one of its routines on or off for the person: it then runs in their own apps. */
export const setMyRoutine = (projectId: string, key: string, enabled: boolean) =>
  api<Routine>(`${P(projectId)}/routines/${encodeURIComponent(key)}/me`, { method: "PUT", body: { enabled } });

/** The AI employee behind a project, or null (also when it can't be read: the page then shows it
 *  as an ordinary agent rather than failing). The owner's comes from their list; a collaborator
 *  reads the shared one by its project id. */
export function loadEmployee(projectId: string, collaborator: boolean): Promise<EmployeeSummary | null> {
  const found: Promise<EmployeeSummary | null> = collaborator
    ? getEmployee(projectId)
    : listEmployees().then((all) => employeeFor(all, projectId));
  return found.catch(() => null);
}

/** Which chat a role gets on an AI employee: the owner's (threads, routines, helpers' threads), a
 *  collaborator's helper-mode test conversation (outside the organisation only), or, for a
 *  co-editor, their own conversation and routines as themselves, like a person it is shared with. */
export type ChatKind = "owner" | "helper" | "person";
export const chatKindFor = (role: "owner" | "editor" | "collaborator" | "use"): ChatKind =>
  role === "collaborator" ? "helper" : role === "editor" || role === "use" ? "person" : "owner";

/** The employee behind a project, if the project is one. */
export const employeeFor = (all: EmployeeSummary[], projectId: string) =>
  all.find((e) => e.agent_id === projectId) ?? null;

export const EMPLOYEE_BADGE = "AI employee";
export const PAUSED_BANNER =
  "This agent is paused, so its routines don't run. Running work finishes, and you can still chat with it.";
/** The paused banner: a collaborator can't test a paused employee, and only the owner resumes it. */
export const pausedBannerText = (collaborator: boolean) =>
  collaborator ? "This AI employee is paused. Its owner can resume it." : PAUSED_BANNER;
export const ROUTINE_THREAD_NOTE = "This thread shows a routine's runs. Ask in the chat instead.";
export const NO_ROUTINES = "No routines: it works when you message it in the chat.";
export const NO_RUNS = "No runs yet. Use Run now to try a routine.";
export const CHAT_EMPTY = "Ask this agent to do something. Its routine runs show in their own threads.";

/** When a routine runs, as the Routines tab says it: "Every Monday at 8:00 (UTC)" or
 *  "When new email arrives — checked every 5 minutes". Never a cron line. */
export function routineSchedule(r: Pick<Routine, "kind" | "cron" | "timezone" | "check_every_minutes">): string {
  if (r.kind === "new_mail") {
    const n = r.check_every_minutes ?? 5;
    return `When new email arrives — checked every ${n === 1 ? "minute" : `${n} minutes`}`;
  }
  return routineWhen({ kind: "schedule", cron: r.cron ?? "", timezone: r.timezone ?? "UTC" });
}

const RUN_WORDS: Record<JobStatus, string> = {
  running: "Running",
  waiting: "Waiting for you",
  done: "Done",
  error: "Failed",
  stopped: "Stopped",
};
export const runWords = (s: JobStatus) => RUN_WORDS[s] ?? "Finished";

/** A timestamp in plain words, in the viewer's own clock ("Mon 8 Dec, 08:00"). */
export function whenWords(iso: string | null | undefined, timeZone?: string): string {
  if (!iso) return "";
  const d = new Date(iso);
  if (Number.isNaN(d.getTime())) return "";
  const parts = (o: Intl.DateTimeFormatOptions) =>
    new Intl.DateTimeFormat("en-GB", { ...o, timeZone }).formatToParts(d);
  const pick = (ps: Intl.DateTimeFormatPart[], t: string) => ps.find((p) => p.type === t)?.value ?? "";
  const date = parts({ weekday: "short", day: "numeric", month: "short" });
  const time = parts({ hour: "2-digit", minute: "2-digit", hourCycle: "h23" });
  return `${pick(date, "weekday")} ${pick(date, "day")} ${pick(date, "month")}, ${pick(time, "hour")}:${pick(time, "minute")}`;
}

/** The routine's last run, in words: its outcome and when, or that it hasn't run. */
export function lastRunText(r: Pick<Routine, "last_outcome" | "last_run_at">, timeZone?: string): string {
  if (!r.last_run_at && !r.last_outcome) return "Hasn't run yet.";
  const when = whenWords(r.last_run_at, timeZone);
  const outcome = r.last_outcome ?? "Ran.";
  return when ? `${outcome} ${when}` : outcome;
}

const DIVIDER = /^Routine: ([^\n]+)$/;

/** A routine run opens with "Routine: <name>" from Zerolag: shown as a divider, not a reply. */
export function dividerName(m: Msg): string | null {
  if (m.role !== "assistant" || m.kind !== "text") return null;
  const text = typeof m.body.text === "string" ? m.body.text.trim() : "";
  const found = DIVIDER.exec(text);
  return found ? found[1].trim() : null;
}

/** The divider that opened the run started at `startedAt`: the last one posted at or before it. */
export function runAnchor(messages: Msg[], startedAt: string | null): string | null {
  const at = startedAt ? new Date(startedAt).getTime() : NaN;
  let found: string | null = null;
  for (const m of messages) {
    if (dividerName(m) === null) continue;
    if (Number.isNaN(at) || new Date(m.created_at).getTime() <= at + 1000) found = m.id;
  }
  return found;
}

/** Where a run is shown: its routine's thread in the employee's chat, scrolled to the run, or an
 *  outside task's own thread. */
export function runHref(projectId: string, run: Pick<RoutineRun, "thread_id" | "started_at" | "outside" | "handoff">): string {
  if (run.outside) return outsideHref(projectId, run.thread_id);
  if (run.handoff) return handoffHref(projectId, run.thread_id);
  const q = new URLSearchParams({ thread: run.thread_id });
  if (run.started_at) q.set("at", run.started_at);
  return `/agents/${projectId}?${q.toString()}`;
}

/** Where an outside task's thread is shown: read-only in the employee's chat view. */
export const outsideHref = (projectId: string, threadId: string) =>
  `/agents/${projectId}?${new URLSearchParams({ thread: threadId, outside: "1" }).toString()}`;
export const OUTSIDE_THREAD_NOTE = "This thread shows a task from outside. Ask in the chat instead.";

/** Who handed a run to this employee, as Work and Activity show it. */
export const askedBy = (from: string) => `Asked by ${from}`;
/** Where a hand-off's thread is shown: read-only in the employee's chat view. */
export const handoffHref = (projectId: string, threadId: string) =>
  `/agents/${projectId}?${new URLSearchParams({ thread: threadId, handoff: "1" }).toString()}`;
/** Where a task's hand-offs (its trace) are shown; from a hand-off's thread (`fromThread`) it
 *  opens over that thread, so Close returns to it. */
export const traceHref = (projectId: string, rootJobId: string, fromThread?: string | null) => {
  const q: Record<string, string> = fromThread ? { thread: fromThread, handoff: "1", trace: rootJobId } : { trace: rootJobId };
  return `/agents/${projectId}?${new URLSearchParams(q).toString()}`;
};
export const HANDOFF_THREAD_NOTE = "This thread shows work another agent asked for. Ask in the chat instead.";

/** The composer is shown only on the chat thread: a routine's thread is read-only. */
export const canMessage = (threadId: string | null | undefined, chatThreadId: string | null | undefined) =>
  !!threadId && threadId === chatThreadId;

// "Last opened" is kept in this browser only (a per-viewer convenience): one map, agent
// (project) id → when its workspace was last opened.
export const OPENED_KEY = "zl-agent-opened";

/** When each agent's workspace was last opened here; empty when storage is blocked. */
export function lastOpened(): Record<string, string> {
  try {
    const raw = window.localStorage.getItem(OPENED_KEY);
    const map: unknown = raw ? JSON.parse(raw) : {};
    return map && typeof map === "object" && !Array.isArray(map) ? (map as Record<string, string>) : {};
  } catch {
    return {};
  }
}

/** Notes that the agent's workspace was opened now. */
export function markOpened(agentId: string, now = new Date()): void {
  try {
    window.localStorage.setItem(OPENED_KEY, JSON.stringify({ ...lastOpened(), [agentId]: now.toISOString() }));
  } catch {
    /* storage blocked: the chip just stays */
  }
}

/** Whether the employee finished work since the person last opened it (`opened` is its entry
 *  in `lastOpened()`). */
export function hasNewResults(e: Pick<EmployeeSummary, "last_result_at">, opened: string | null | undefined): boolean {
  if (!e.last_result_at) return false;
  if (!opened) return true;
  return new Date(e.last_result_at).getTime() > new Date(opened).getTime();
}

/** How many employees have results the person hasn't opened. */
export function countNewResults(all: Pick<EmployeeSummary, "agent_id" | "last_result_at">[], opened = lastOpened()): number {
  return all.filter((e) => hasNewResults(e, opened[e.agent_id])).length;
}

/** An approved AI employee's plan in the builder: still open to a change (a new plan version;
 *  approving it re-activates the employee). Nothing is built for an employee. */
export const isActiveEmployeePlan = (d: { status: string; prd: { template: string } | null }) =>
  d.status === "ready" && d.prd?.template === "employee";

export const EMPLOYEE_CHANGE_PLACEHOLDER = "Describe what should change…";
/** A collaborator's change to an AI employee: only the owner puts it live (the approve route says the same). */
export const OWNER_PUTS_LIVE = "Only the owner can put a change to an AI employee live. They'll see it waiting.";
export const EMPLOYEE_ACTIVE_NOTE = "This AI employee is working on its approved plan. Describe a change to plan a new version.";

// --- Outside access: other software hands the employee tasks with a key ---------------------

export interface OutsideKey {
  id: string;
  name: string;
  created_at: string | null;
  last_used_at: string | null;
}
export interface OutsideTask {
  id: string;
  status: string;
  /** null while the task is queued */
  thread_id: string | null;
  created_at: string | null;
  /** the first words of the task */
  title: string;
  /** the name of the key it came with (kept after the key is revoked) */
  key_name: string;
}
export interface OutsideAccess {
  enabled: boolean;
  slug: string | null;
  base_url: string | null;
  keys: OutsideKey[];
  has_webhook_secret: boolean;
  recent_tasks: OutsideTask[];
  /** only in the answer to the first Turn on */
  webhook_secret?: string;
}

const O = (id: string) => `${E}/${id}/outside`;
export const getOutsideAccess = (id: string) => api<OutsideAccess>(O(id));
export const enableOutsideAccess = (id: string) => api<OutsideAccess>(`${O(id)}/enable`, { method: "POST" });
export const disableOutsideAccess = (id: string) => api<{ enabled: boolean }>(`${O(id)}/disable`, { method: "POST" });
export const createOutsideKey = (id: string, name: string) =>
  api<{ key: OutsideKey; plaintext: string }>(`${O(id)}/keys`, { method: "POST", body: { name } });
export const revokeOutsideKey = (id: string, keyId: string) =>
  api<void>(`${O(id)}/keys/${encodeURIComponent(keyId)}`, { method: "DELETE" });
export const rotateWebhookSecret = (id: string) =>
  api<{ webhook_secret: string }>(`${O(id)}/webhook-secret`, { method: "POST" }).then((r) => r.webhook_secret);

export const OUTSIDE_OFF_NOTE =
  "Let your own software and AI tools hand this AI employee tasks. Actions still wait for your approval.";
export const ROTATE_CONFIRM = "The old secret stops working at once. Update your software with the new one.";
export const SHOWN_ONCE = "Copy it now: it won't be shown again.";
export const TURN_OFF_CONFIRM =
  "Every key is revoked and tasks still waiting to start are cancelled. Tasks already running carry on. Turning it on again needs new keys.";
export const REVOKE_NOTE = "Revoking a key cancels its tasks still waiting to start. Tasks already running carry on.";
/** Where an outside task came from, as Activity and the task list show it. */
export const fromOutside = (keyName: string) => `From outside · ${keyName}`;
export const OUTSIDE_STATUS: Record<string, string> = {
  queued: "Waiting to start",
  running: "Working",
  waiting: "Waiting for your OK",
  succeeded: "Done",
  failed: "Failed",
  cancelled: "Cancelled",
  stopped: "Stopped",
  expired: "Expired",
};
export const outsideStatus = (s: string) => OUTSIDE_STATUS[s] ?? s;

/** The call that hands the employee a task, with `$KEY` standing for one of its keys. */
export function outsideSnippet(baseUrl: string): string {
  return [
    `curl -X POST ${baseUrl}/v1/tasks \\`,
    `  -H "Authorization: Bearer $KEY" \\`,
    `  -H "Content-Type: application/json" \\`,
    `  -d '{"input": "What needs my attention today?"}'`,
  ].join("\n");
}

/** The config an MCP client (Claude Code, Cursor and other MCP clients) takes; the key stays a placeholder. */
export function mcpSnippet(baseUrl: string): string {
  const slug = baseUrl.replace(/\/+$/, "").split("/").pop() ?? "employee";
  return JSON.stringify(
    { mcpServers: { [slug]: { type: "http", url: `${baseUrl}/mcp`, headers: { Authorization: "Bearer <your key>" } } } },
    null,
    2,
  );
}

/** Where an A2A client finds the employee's public card. */
export const a2aCardUrl = (baseUrl: string) => `${baseUrl}/.well-known/agent-card.json`;
