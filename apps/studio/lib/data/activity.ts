import { api } from "../api";
import { SAMPLE_ACTIVITY } from "../sample/activity";
import { clone, delay } from "./delay";
import type { ProjectRun, Run, RunsPage, Task, TaskDetail, TasksPage } from "./types";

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

// --- Long-running agents' tasks ---------------------------------------------------------------

const tasksPath = (id: string) => `/api/projects/${encodeURIComponent(id)}/tasks`;

/** A page of a long-running agent's tasks, newest first, optionally of one status. */
export async function listProjectTasks(
  id: string,
  opts: { cursor?: string | null; status?: string | null } = {},
): Promise<TasksPage> {
  const q = new URLSearchParams();
  if (opts.cursor) q.set("cursor", opts.cursor);
  if (opts.status) q.set("status", opts.status);
  const qs = q.toString().replace(/\+/g, "%20");
  return api<TasksPage>(qs ? `${tasksPath(id)}?${qs}` : tasksPath(id));
}

/** How many pages a client-side filter reads, at most, looking for a match. */
export const MAX_FILTER_PAGES = 5;

/**
 * A page of tasks that pass `keep` (a filter the agent can't apply itself): it reads on
 * while a page has no match and there are more, up to `MAX_FILTER_PAGES` pages, so the
 * list isn't empty above "Load more" while matches sit a page further down.
 */
export async function listMatchingTasks(
  list: (cursor: string | null) => Promise<TasksPage>,
  keep: (t: Task) => boolean,
  cursor: string | null = null,
): Promise<TasksPage> {
  let page = await list(cursor);
  const tasks = page.tasks.filter(keep);
  for (let n = 1; tasks.length === 0 && page.nextCursor && !page.error && n < MAX_FILTER_PAGES; n++) {
    page = await list(page.nextCursor);
    tasks.push(...page.tasks.filter(keep));
  }
  return { ...page, tasks };
}

/** One task in full: its items and events. */
export async function getProjectTask(id: string, taskId: string): Promise<TaskDetail> {
  return api<TaskDetail>(`${tasksPath(id)}/${encodeURIComponent(taskId)}`);
}
