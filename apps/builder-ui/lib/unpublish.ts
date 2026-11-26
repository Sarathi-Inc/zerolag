// Unpublishing an agent (#276): who may, and what it did, in words.

export interface Unpublished {
  agent_id: string;
  status: "unpublished";
  versions: string[];
  triggers_paused: number;
  runs_in_flight: number;
  runs_cancelled: number;
}

/** Owners, admins and publishers take an agent offline. */
export function canUnpublish(roles: string[]): boolean {
  return ["owner", "admin", "publisher"].some((r) => roles.includes(r));
}

/** Cancelling someone else's run is for owners and operators. */
export function canCancelRuns(roles: string[]): boolean {
  return ["owner", "operator"].some((r) => roles.includes(r));
}

function count(n: number, one: string, many = `${one}s`): string {
  return `${n} ${n === 1 ? one : many}`;
}

export function unpublishedText(done: Unpublished): string {
  const parts = [`${done.agent_id} is unpublished (${count(done.versions.length, "version")}).`];
  if (done.triggers_paused) parts.push(`${count(done.triggers_paused, "trigger")} paused.`);
  if (done.runs_cancelled) parts.push(`${count(done.runs_cancelled, "run")} cancelled.`);
  if (done.runs_in_flight)
    parts.push(`${count(done.runs_in_flight, "run")} still going will finish.`);
  return parts.join(" ");
}
