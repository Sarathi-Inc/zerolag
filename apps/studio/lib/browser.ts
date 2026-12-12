import { api } from "./api";

/** Typed client for /api/browser (runs, live view, saved logins) plus display helpers. */

export type RunStatus = "running" | "waiting_approval" | "needs_you" | "done" | "error" | "stopped";

export interface BrowserRun {
  id: string;
  goal: string;
  /** the agent's name */
  agent: string;
  status: RunStatus;
  needs: "approval" | "you" | null;
  message: string | null;
  error: string | null;
  steps: number;
  minutes: number;
  created_at: string | null;
  ended_at: string | null;
}

export interface BrowserRunDetail extends BrowserRun {
  approval_id: string | null;
  /** only while the run is active; shown in the frame, never as text */
  live_view_url: string | null;
  result: unknown;
}

export interface BrowserProfile {
  id: string;
  name: string;
  created_at: string | null;
  last_used_at: string | null;
}

const B = "/api/browser";

export const browserEnabled = () => api<{ enabled: boolean }>(B).then((r) => r.enabled);
export const listRuns = () => api<BrowserRun[]>(`${B}/runs`);
export const getRun = (id: string) => api<BrowserRunDetail>(`${B}/runs/${id}`);
export const takeOver = (id: string) => api<BrowserRunDetail>(`${B}/runs/${id}/takeover`, { method: "POST" });
export const resumeRun = (id: string) => api<BrowserRunDetail>(`${B}/runs/${id}/resume`, { method: "POST" });
export const stopRun = (id: string) => api<BrowserRunDetail>(`${B}/runs/${id}/stop`, { method: "POST" });
export const listProfiles = () => api<BrowserProfile[]>(`${B}/profiles`);
export const createProfile = (name: string) => api<BrowserProfile>(`${B}/profiles`, { method: "POST", body: { name } });
export const deleteProfile = (id: string) => api<void>(`${B}/profiles/${id}`, { method: "DELETE" });
/** Opens a live-view session on the start page so the person can log in to the saved login. */
export const startLoginSession = (profileId: string, startUrl: string) =>
  api<BrowserRunDetail>(`${B}/profiles/${profileId}/login`, { method: "POST", body: { start_url: startUrl } });

export const POLL_EVERY_MS = 3000;
export const TAKE_OVER_TEXT = "I need you to take over in the live view.";
export const EMPTY_RUNS = "No browser jobs yet.";
export const EMPTY_LOGINS = "No website logins yet.";
export const LOGINS_NOTE = "For sites with no app connection. The browser signs in with these.";

/** The line under a website login: when an agent last signed in with it. */
export function loginNote(p: Pick<BrowserProfile, "last_used_at">): string {
  if (!p.last_used_at) return "Not used yet";
  const d = new Date(p.last_used_at);
  if (Number.isNaN(d.getTime())) return "Not used yet";
  return `Last used ${d.toLocaleDateString(undefined, { day: "numeric", month: "short" })}`;
}
export const LOGIN_HELP = "Log in on the page below, then save the login. Zerolag never sees your password.";

// --- display ---------------------------------------------------------------------------------

export const STATUS_LABEL: Record<RunStatus, string> = {
  running: "Running",
  waiting_approval: "Waiting for approval",
  needs_you: "Needs you",
  done: "Done",
  error: "Failed",
  stopped: "Stopped",
};
export type ChipTone = "success" | "warning" | "danger" | "muted";
const TONE: Record<RunStatus, ChipTone> = {
  running: "warning",
  waiting_approval: "warning",
  needs_you: "warning",
  done: "success",
  error: "danger",
  stopped: "muted",
};
export const statusChip = (status: string): { label: string; tone: ChipTone } => ({
  label: STATUS_LABEL[status as RunStatus] ?? "Unknown",
  tone: TONE[status as RunStatus] ?? "muted",
});

export const isActive = (status: string) =>
  status === "running" || status === "waiting_approval" || status === "needs_you";
/** The Take over banner shows only when the run needs the person. */
export const showTakeover = (run: Pick<BrowserRun, "status">) => run.status === "needs_you";
/** The live view frame shows only while the run is active and the API gave a view. */
export const showLiveView = (run: Pick<BrowserRunDetail, "status" | "live_view_url">) =>
  isActive(run.status) && !!run.live_view_url;

export function duration(run: Pick<BrowserRun, "minutes">): string {
  const m = run.minutes;
  if (m < 1) return "Under a minute";
  return `${Math.round(m)} min`;
}
export const stepsText = (n: number) => `${n} ${n === 1 ? "step" : "steps"}`;

/** The result as plain text (never HTML). */
export function resultText(result: unknown): string | null {
  if (result == null) return null;
  if (typeof result === "string") return result;
  const r = result as { answer?: unknown; result?: unknown; text?: unknown };
  for (const v of [r.answer, r.result, r.text]) if (typeof v === "string") return v;
  return JSON.stringify(result, null, 2);
}

/** Only an https live view is framed. */
export const safeFrameUrl = (url: string | null | undefined) =>
  url && /^https:\/\//i.test(url) ? url : null;

/** Add login needs a name and a start page; a bare host gets https. */
export function normalizeStartUrl(raw: string): string | null {
  const t = raw.trim();
  if (!t) return null;
  try {
    const u = new URL(/^https?:\/\//i.test(t) ? t : `https://${t}`);
    return u.protocol === "https:" || u.protocol === "http:" ? u.toString() : null;
  } catch {
    return null;
  }
}
