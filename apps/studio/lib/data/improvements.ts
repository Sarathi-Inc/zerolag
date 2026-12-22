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
  /** missing on one of the owner's tests a collaborator can't see (`hidden`) */
  input?: string | { role: string; content: string }[];
  live: boolean;
  candidate: boolean;
  regression: boolean;
  failures?: string[];
  hidden?: boolean;
}

/** One pool's results on the candidate. */
export interface PoolScore {
  passed: number;
  total: number;
  fixed: number;
  broken: number;
}

/** Live against candidate; null when not measured on both sides. */
export interface Measure {
  live: number | null;
  candidate: number | null;
}

/** The release gate's scorecard (Level 8). */
export interface Scorecard {
  pools: { learn: PoolScore; hidden: PoolScore; core: PoolScore };
  score: Measure;
  cost: Measure;
  seconds: Measure;
  anchors: { agreed: number; judged: number; ready: boolean };
  /** failingLive: core tests failing on the live version as well (a warning, not a block) */
  core: { ready: boolean; failingLive?: number };
  rules: { ops: number; chars: number };
  /** the first failed rule, null when it passed */
  failedRule: string | null;
  failed: string[];
}

/** Who started an improvement: the owner, or the agent (fixes waiting, weekly check, results
 *  dropped, a rule nobody needed). */
export type ImprovementTrigger = "owner" | "editor" | "collaborator" | "token" | "fixes" | "weekly" | "drift" | "tidy";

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
  trigger?: ImprovementTrigger;
  /** null before the release gate ran (a Level 7 proposal) */
  gatePassed?: boolean | null;
  gateRule?: string | null;
  scorecard?: Scorecard | null;
  /** the improver's own reason when learned rules can't fix it (model text: shown as plain
   *  text only, never as markup); null otherwise */
  builderRequest?: string | null;
  /** why a proposal the agent made waits for the owner (Zerolag's sentence); null otherwise */
  askReason?: string | null;
  /** who released it: "owner", or "agent" when it released itself; null until released */
  releasedBy?: "owner" | "agent" | "editor" | null;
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

/** Approve the proposal, with the owner's edited sentence when given, accepting the gate's
 *  warnings when asked; answers with the Changes. */
export const approveImprovement = (id: string, iid: string, sentence?: string, acceptWarnings = false) =>
  api<Changes>(`${one(id, iid)}/approve`, {
    method: "POST",
    body: { ...(sentence ? { sentence } : {}), ...(acceptWarnings ? { acceptWarnings: true } : {}) },
  });

export const discardImprovement = (id: string, iid: string, reason?: string) =>
  api<Improvement>(`${one(id, iid)}/discard`, { method: "POST", body: reason ? { reason } : {} });
