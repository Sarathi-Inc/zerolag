import { api } from "../api";
import type { Changes } from "./changes";
import type { FeedbackItem } from "./feedback";

/** One line of the learned rules' change: kept (" "), added ("+") or removed ("-"). */
export interface DiffLine {
  op: " " | "+" | "-";
  text: string;
}

/** One saved test, on the live version and on the candidate. */
export interface ImprovementResult {
  caseId: string;
  input: string | { role: string; content: string }[];
  live: boolean;
  candidate: boolean;
  regression: boolean;
  failures: string[];
}

export type ImprovementStatus = "running" | "review" | "failed" | "approved" | "discarded";

/** An improvement: running, a proposal waiting for review, or how it ended. */
export interface Improvement {
  id: string;
  status: ImprovementStatus;
  /** what it is doing now, as a sentence, while running */
  stage: string | null;
  attempt: number;
  maxAttempts: number;
  baseVersion: number | null;
  proposedVersion: number | null;
  sentence: string | null;
  oldRules: string | null;
  newRules: string | null;
  diff: DiffLine[];
  livePassed: number;
  liveTotal: number;
  candidatePassed: number;
  candidateTotal: number;
  regressions: number;
  results: ImprovementResult[];
  feedback: FeedbackItem[];
  error: string | null;
  canApprove: boolean;
  /** why Approve is off, as the server's sentence; null when it can be approved */
  approveBlocked: string | null;
  canRetry: boolean;
  createdAt: string | null;
  finishedAt: string | null;
}

export interface LatestImprovement {
  improvement: Improvement | null;
  /** accepted fixes from feedback not yet in a version */
  waitingFixes: number;
  /** whether Zerolag suggests improving now */
  suggest: boolean;
}

const base = (id: string) => `/api/projects/${encodeURIComponent(id)}/improvements`;
const one = (id: string, iid: string) => `${base(id)}/${encodeURIComponent(iid)}`;

export const getLatestImprovement = (id: string) => api<LatestImprovement>(`${base(id)}/latest`);

export const getImprovement = (id: string, iid: string) => api<Improvement>(one(id, iid));

export const startImprovement = (id: string) => api<Improvement>(base(id), { method: "POST", body: {} });

export const retryImprovement = (id: string, iid: string) => api<Improvement>(`${one(id, iid)}/retry`, { method: "POST", body: {} });

/** Approve the proposal, with the owner's edited sentence when given; answers with the Changes. */
export const approveImprovement = (id: string, iid: string, sentence?: string) =>
  api<Changes>(`${one(id, iid)}/approve`, { method: "POST", body: sentence ? { sentence } : {} });

export const discardImprovement = (id: string, iid: string, reason?: string) =>
  api<Improvement>(`${one(id, iid)}/discard`, { method: "POST", body: reason ? { reason } : {} });
