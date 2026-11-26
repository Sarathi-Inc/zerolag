// Triggers (ADR 0018, #241): what an agent's spec declares, and the ones people turned on.

export interface DeclaredTrigger {
  schedule?: { cron: string; timezone?: string };
  gmail?: {
    connector: string;
    labels?: string[];
    from_contains?: string;
    subject_contains?: string;
    every_minutes?: number;
  };
  overlap?: "skip" | "buffer_one" | "allow_all";
}

export interface Firing {
  scheduled_at: string | null;
  outcome: "started" | "succeeded" | "failed" | "refused" | "skipped";
  reason: string | null;
  run_id: string | null;
  at: string;
}

export interface TriggerView {
  agent_id: string;
  name: string;
  kind: "schedule" | "gmail";
  version: string;
  owner: string;
  state: "on" | "paused";
  paused_reason: string | null;
  failures: number;
  authorized_until: string;
  next_firings: string[];
  firings: Firing[];
  /** A Gmail trigger's last poll, and what it found (#277); null until it has polled. */
  last_checked_at?: string | null;
  last_check?: string | null;
}

/** When it last checked and what it found, e.g. "Checked 3 min ago: nothing new". */
export function checkedText(view: TriggerView, now: Date = new Date()): string | null {
  if (!view.last_checked_at) return null;
  const seconds = Math.max(0, Math.round((now.getTime() - new Date(view.last_checked_at).getTime()) / 1000));
  const when =
    seconds < 60
      ? "just now"
      : seconds < 3600
        ? `${Math.floor(seconds / 60)} min ago`
        : seconds < 86400
          ? `${Math.floor(seconds / 3600)} h ago`
          : new Date(view.last_checked_at).toLocaleString();
  return `Checked ${when}${view.last_check ? `: ${view.last_check}` : ""}.`;
}

/** What a declared trigger does, in words. */
export function describeTrigger(t: DeclaredTrigger): string {
  if (t.schedule) {
    const zone = t.schedule.timezone ?? "UTC";
    return `On the schedule ${t.schedule.cron} (${zone})`;
  }
  if (t.gmail) {
    const every = t.gmail.every_minutes ?? 5;
    const parts = [`labelled ${(t.gmail.labels ?? ["INBOX"]).join(" and ")}`];
    if (t.gmail.from_contains) parts.push(`from ${t.gmail.from_contains}`);
    if (t.gmail.subject_contains) parts.push(`about ${t.gmail.subject_contains}`);
    return `For each new email ${parts.join(", ")}, checked every ${every} minute${every === 1 ? "" : "s"}`;
  }
  return "A trigger";
}

/** Each declared trigger, with the one that's on (if any). */
export function triggerRows(
  declared: Record<string, DeclaredTrigger> | undefined,
  on: TriggerView[],
): { name: string; declared: DeclaredTrigger; view: TriggerView | null }[] {
  return Object.keys(declared ?? {})
    .sort()
    .map((name) => ({
      name,
      declared: declared![name],
      view: on.find((v) => v.name === name) ?? null,
    }));
}

/** Its state, and what to do about it. */
export function stateText(v: TriggerView, now: Date = new Date()): string {
  if (v.state === "paused") return `Paused: ${v.paused_reason ?? "by someone"}`;
  const lapses = new Date(v.authorized_until);
  const days = Math.ceil((lapses.getTime() - now.getTime()) / 86_400_000);
  if (days <= 7) {
    return `On, as ${v.owner}, whose authorization lapses in ${Math.max(days, 0)} day${
      days === 1 ? "" : "s"
    }: they resume it to renew`;
  }
  return `On, as ${v.owner}`;
}

/** How a firing went, as a person would say it. */
export function firingText(f: Firing): string {
  switch (f.outcome) {
    case "started":
      return "Running";
    case "succeeded":
      return "The run succeeded";
    case "failed":
      return `The run failed${f.reason ? `: ${f.reason}` : ""}`;
    case "refused":
      return `Not started: ${f.reason ?? "refused"}`;
    case "skipped":
      return `Skipped${f.reason ? `: ${f.reason}` : ""}`;
  }
}

/** Who may turn triggers on: the `triggers` permission (owner, admin, operator). */
export function canTurnOn(roles: string[]): boolean {
  return ["owner", "admin", "operator"].some((r) => roles.includes(r));
}
