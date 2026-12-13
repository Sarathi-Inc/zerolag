import { api } from "../api";

export type AutonomyMode = "earned" | "suggest" | "off";
export type PoolsStatus = "none" | "generating" | "ready" | "failed";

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
}

const base = (id: string) => `/api/projects/${encodeURIComponent(id)}/autonomy`;

export const getAutonomy = (id: string) => api<Autonomy>(base(id));

export const setAutonomyMode = (id: string, mode: AutonomyMode) => api<Autonomy>(base(id), { method: "PUT", body: { mode } });

/** Write the agent's missing Hidden and Core tests again (after a failure). */
export const preparePools = (id: string) => api<{ poolsStatus: PoolsStatus }>(`${base(id)}/prepare`, { method: "POST", body: {} });
