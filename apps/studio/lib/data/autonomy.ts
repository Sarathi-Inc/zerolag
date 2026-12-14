import { api } from "../api";

export type AutonomyMode = "earned" | "suggest" | "off";
export type PoolsStatus = "none" | "generating" | "ready" | "failed";

/** A release being watched: shadow (an AI employee's new version tries jobs alongside), canary
 *  (it takes the next few jobs), then watching (real runs, until 30 or 7 days). `kind` "rules" is
 *  the agent's own rules change, which it undoes by itself if things get worse; "owner" is the
 *  owner's own change, only reported. */
export interface ReleaseWatch {
  version: number;
  previous: number | null;
  kind: "rules" | "owner";
  stage: "shadow" | "canary" | "watching";
  runs: number;
  runsNeeded: number;
  startedAt: string;
  shadow: { done: number; of: number };
  canary: { done: number; of: number };
}

/** An agent's self-improvement setting, the standing it has earned, and its Hidden and Core tests. */
export interface Autonomy {
  mode: AutonomyMode;
  standing: "suggest" | "automatic";
  cleanReleases: number;
  /** what releasing by itself needs */
  needed: { cleanReleases: number; anchors: number; core: number; hidden: number };
  /** what it has: the owner's usable ratings, core and hidden tests */
  have: { anchors: number; core: number; hidden: number };
  poolsStatus: PoolsStatus;
  /** why writing its tests failed, as a sentence */
  poolsError: string | null;
  /** each core test's input as one line (never its checks) */
  coreTests: { id: string; input: string }[];
  /** false for a long-running agent */
  available: boolean;
  /** paused after two rollbacks in 14 days, until the owner turns it back on */
  pausedAfterRollbacks?: boolean;
  /** the release being watched now, if any */
  watch?: ReleaseWatch | null;
  /** automatic improvements started today (UTC) */
  automaticToday?: number;
}

const base = (id: string) => `/api/projects/${encodeURIComponent(id)}/autonomy`;

export const getAutonomy = (id: string) => api<Autonomy>(base(id));

export const setAutonomyMode = (id: string, mode: AutonomyMode) => api<Autonomy>(base(id), { method: "PUT", body: { mode } });

/** Write the agent's missing Hidden and Core tests again (after a failure). */
export const preparePools = (id: string) => api<{ poolsStatus: PoolsStatus }>(`${base(id)}/prepare`, { method: "POST", body: {} });

/** Turn self-improvement back on after it was paused by two rollbacks. */
export const resumeAutonomy = (id: string) => api<Autonomy>(base(id), { method: "PUT", body: { resume: true } });
