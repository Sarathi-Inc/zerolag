import { api } from "../api";
import type { DiffLine, ImprovementTrigger, Scorecard } from "./improvements";

/** The approved improvement behind an `improve` version. */
export interface VersionImprovement {
  id: string;
  feedbackCount: number;
  livePassed: number;
  liveTotal: number;
  candidatePassed: number;
  candidateTotal: number;
  approvedAt: string | null;
  diff: DiffLine[];
  trigger?: ImprovementTrigger;
}

/** One saved build of an agent. */
export interface AgentVersion {
  number: number;
  kind: string;
  summary: string;
  createdAt: string;
  planVersion: number | null;
  casesPassed: number;
  casesTotal: number;
  /** on `improve` versions: what it came from and how it compared */
  improvement?: VersionImprovement | null;
  /** an owner's rebuild checked against the saved tests, as a warning; null when not checked */
  check?: RebuildCheck | null;
}

/** An owner's rebuild checked against the saved tests: the gate rules it failed (a warning,
 *  never a block) and its scorecard. */
export interface RebuildCheck {
  status: "pending" | "running" | "done" | "failed";
  warnings: string[];
  scorecard: Scorecard | null;
}

/** A line of the agent's history that is not a version (a revert, a saved test changed). */
export interface ChangeLine {
  id: string;
  kind: string;
  summary: string;
  versionNumber: number | null;
  createdAt: string;
  /** "agent" when the agent made it by itself (a rollback); "editor" when a co-editor did;
   *  "collaborator" when someone from outside the organisation the owner shared it with did;
   *  "token" when the owner's AI tool did, with a personal token */
  actor?: "owner" | "agent" | "editor" | "collaborator" | "token";
  /** a co-editor's email (null for the owner, a token, the agent, and to an outside collaborator) */
  actorEmail?: string | null;
  /** why the agent made it, as a sentence */
  reason?: string | null;
}

export interface Changes {
  current: number | null;
  /** an AI employee's learned rules on its current version; null for a built agent */
  currentRules?: string | null;
  live: number | null;
  versions: AgentVersion[];
  changes: ChangeLine[];
  /** after approving an AI employee's improvement: what happens next (it tries jobs alongside
   *  first, or takes the next few), as a sentence */
  notice?: string | null;
}

export type CaseSource = string;

/** A saved test case: `case` is the editable JSON (input, checks, …). */
/** Learn: the improver may see it; Hidden: held out from the improver; Core: must always pass. */
export type CasePool = "learn" | "hidden" | "core";

export interface SavedCase {
  id: string;
  source: CaseSource;
  /** missing on an older answer: a Learn case */
  pool?: CasePool;
  case: Record<string, unknown>;
  createdAt: string;
  updatedAt: string;
}

/** A result row. A collaborator gets the owner's tests' rows cut to pass or fail (`hidden`):
 *  no input, no failures. */
export interface CaseResultRow {
  index: number;
  input?: string | { role: string; content: string }[];
  passed: boolean;
  flaky?: boolean;
  failures?: string[];
  hidden?: boolean;
  needs_documents?: boolean;
  caseId?: string | null;
}

export interface CaseRun {
  id: string;
  version: number;
  status: "running" | "done" | "failed";
  passed: number;
  total: number;
  results: CaseResultRow[];
  error: string | null;
}

const base = (id: string) => `/api/projects/${encodeURIComponent(id)}`;

export const getChanges = (id: string) => api<Changes>(`${base(id)}/changes`);

export const revertToVersion = (id: string, version: number) =>
  api<Changes>(`${base(id)}/changes/revert`, { method: "POST", body: { version } });

/** The saved tests, and (for a collaborator on an AI employee) how many of the owner's aren't shown. */
export async function listSavedCases(id: string): Promise<{ cases: SavedCase[]; hiddenCount: number }> {
  const r = await api<{ cases: SavedCase[]; hiddenCount?: number }>(`${base(id)}/cases`);
  return { cases: r.cases, hiddenCount: r.hiddenCount ?? 0 };
}

export async function listCases(id: string): Promise<SavedCase[]> {
  return (await listSavedCases(id)).cases;
}

export const addCase = (id: string, c: unknown) => api<SavedCase>(`${base(id)}/cases`, { method: "POST", body: { case: c } });

export const updateCase = (id: string, caseId: string, c: unknown) =>
  api<SavedCase>(`${base(id)}/cases/${encodeURIComponent(caseId)}`, { method: "PUT", body: { case: c } });

export const removeCase = (id: string, caseId: string) =>
  api<void>(`${base(id)}/cases/${encodeURIComponent(caseId)}`, { method: "DELETE" });

export const startCaseRun = (id: string, version: number) =>
  api<{ id: string }>(`${base(id)}/cases/runs`, { method: "POST", body: { version } });

export const getCaseRun = (id: string, runId: string) => api<CaseRun>(`${base(id)}/cases/runs/${encodeURIComponent(runId)}`);

/** The newest test run for the agent (any version); an ApiError 404 when there is none yet. */
export const getLatestCaseRun = (id: string) => api<CaseRun>(`${base(id)}/cases/runs/latest`);
