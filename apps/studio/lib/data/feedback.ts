import { api } from "../api";

export type FeedbackLabel = "unlabelled" | "fix" | "preference" | "duplicate" | "suspicious";
export type FeedbackStatus =
  | "received"
  | "case_waiting"
  | "case_added"
  | "preference"
  | "duplicate"
  | "dismissed"
  | "proposed"
  | "live"
  | "reverted";

export interface FeedbackTurn {
  role: string;
  content: string;
}

/** One piece of feedback in the inbox (the API's item JSON). */
export interface FeedbackItem {
  id: string;
  /** `rollback`: a run that went wrong on a version the agent rolled back by itself;
   *  `collaborator`: someone the owner shared the agent with */
  /** `handoff`: another agent sent the answer back (its "what to fix" is the note) */
  source: "owner" | "caller" | "rollback" | "collaborator" | "handoff" | "token";
  runId: string;
  rating: "up" | "down";
  correction: string | null;
  input: string | null;
  output: string | null;
  history: FeedbackTurn[] | null;
  /** whether the rating came with a user of the agent (the id itself never reaches Studio) */
  hasUser: boolean;
  label: FeedbackLabel;
  labelReason: string | null;
  duplicateOf: string | null;
  status: FeedbackStatus;
  /** the status as people read it, from the server ("Live in v6") */
  statusText: string;
  statusNote: string | null;
  draft: Record<string, unknown> | null;
  caseId: string | null;
  createdAt: string;
  updatedAt: string;
}

export type FeedbackCounts = Record<FeedbackStatus, number>;

export interface FeedbackPage {
  items: FeedbackItem[];
  counts: FeedbackCounts;
  /** items that couldn't be opened (sealed under another key) and are left out of the list */
  unreadable?: number;
  nextCursor: string | null;
}

const base = (id: string) => `/api/projects/${encodeURIComponent(id)}/feedback`;

/** Where a rating comes from: an agent's Try or Runs tab, or an AI employee's chat or routine run. */
export type RateFrom = "test" | "activity" | "chat" | "routine";

/** Rate a run (an agent's run, or an AI employee's job). */
export const rateRun = (id: string, body: { runId: string; rating: "up" | "down"; correction?: string; from: RateFrom }) =>
  api<FeedbackItem>(base(id), { method: "POST", body });

export function listFeedback(id: string, opts: { status?: string | null; label?: string | null; cursor?: string | null } = {}) {
  const q = new URLSearchParams();
  if (opts.status) q.set("status", opts.status);
  if (opts.label) q.set("label", opts.label);
  if (opts.cursor) q.set("cursor", opts.cursor);
  const qs = q.toString();
  return api<FeedbackPage>(qs ? `${base(id)}?${qs}` : base(id));
}

const item = (id: string, fid: string) => `${base(id)}/${encodeURIComponent(fid)}`;

export const acceptFeedback = (id: string, fid: string, c?: unknown) =>
  api<FeedbackItem>(`${item(id, fid)}/accept`, { method: "POST", body: c === undefined ? {} : { case: c } });
export const dismissFeedback = (id: string, fid: string, reason?: string) =>
  api<FeedbackItem>(`${item(id, fid)}/dismiss`, { method: "POST", body: reason ? { reason } : {} });
export const relabelFeedback = (id: string, fid: string, label: FeedbackLabel) =>
  api<FeedbackItem>(`${item(id, fid)}/label`, { method: "POST", body: { label } });
export const sortFeedback = (id: string, fid: string) => api<FeedbackItem>(`${item(id, fid)}/sort`, { method: "POST", body: {} });
export const savePreference = (id: string, fid: string) =>
  api<FeedbackItem>(`${item(id, fid)}/save-preference`, { method: "POST", body: {} });
