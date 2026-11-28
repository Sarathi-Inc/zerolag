import { api } from "../api";
import { SAMPLE_ACTIVITY } from "../sample/activity";
import { clone, delay } from "./delay";
import type { ProjectRun, Run, RunsPage } from "./types";

/** Sample agents only (the UI kit and the sweep). */
export async function listActivity(agentId: string): Promise<Run[]> {
  await delay();
  return clone(SAMPLE_ACTIVITY[agentId] ?? []);
}

const runsPath = (id: string) => `/api/projects/${encodeURIComponent(id)}/runs`;

/** A page of a real agent's runs, newest first, read from its deployed (else test) copy. */
export async function listProjectRuns(id: string, opts: { limit?: number; cursor?: string | null } = {}): Promise<RunsPage> {
  const q = new URLSearchParams({ limit: String(opts.limit ?? 20) });
  if (opts.cursor) q.set("cursor", opts.cursor);
  return api<RunsPage>(`${runsPath(id)}?${q.toString().replace(/\+/g, "%20")}`);
}

/** One run in full (the list truncates long fields). */
export async function getProjectRun(id: string, runId: string): Promise<ProjectRun> {
  return api<ProjectRun>(`${runsPath(id)}/${encodeURIComponent(runId)}`);
}
