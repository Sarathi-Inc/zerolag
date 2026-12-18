/** Home's briefing: `GET /api/home` and the words Home shows for it. */
import { api } from "./api";
import { appName } from "./approvals";
import { markNoticeRead } from "./data/notices";

export type Need =
  | { kind: "approvals"; count: number; agent_id?: null; agent_name?: null }
  /** Delegate's own OKs, which Approvals doesn't list, and its questions waiting for an
   *  answer: `count` is both, `oks` and `asks` each; `thread_id` is the task of the newest. */
  | {
      kind: "delegate";
      count: number;
      thread_id?: string | null;
      oks?: number;
      asks?: number;
      agent_id?: null;
      agent_name?: null;
    }
  | {
      kind: "proposal";
      count: number;
      agent_id: string;
      agent_name: string;
      passed: number | null;
      total: number | null;
    }
  | { kind: "connection"; count: number; app: string; label: string | null }
  | { kind: "memories"; count: number }
  | { kind: "stopped"; count: number; agent_id: string; agent_name: string }
  /** An unread notice that needs the person (a rollback, a pause): Zerolag's own sentences. */
  | {
      kind: "notice";
      count: number;
      notice_id: string;
      notice_kind: string;
      agent_id: string | null;
      agent_name: string | null;
      title: string;
      body: string;
    };

export type FeedKind =
  | "job_done"
  | "job_error"
  | "proposal"
  | "version"
  | "revert"
  | "approval_approved"
  | "approval_rejected"
  | "delegate_done"
  | "notice";

export interface FeedItem {
  /** ISO time, UTC. */
  at: string;
  kind: FeedKind;
  agent_id: string | null;
  agent_name: string | null;
  /** A Delegate receipt's (`delegate_done`) task, or the task an OK of Delegate's was decided in. */
  thread_id?: string | null;
  /** A Delegate receipt's task title, or a notice's title. */
  title?: string | null;
  /** Set only on a notice (a watch's report): marked read when opened. */
  notice_id?: string | null;
  /** A notice's kind (`released`, `promoted`, `watch_report`, …). */
  notice_kind?: string | null;
  /** A release the agent made by itself that is still live: Undo goes back to this version. */
  undo_to?: number | null;
  /** An approval answered in an app, not Zerolag: "{token} · {person}" (the app's words). */
  decided_via?: string | null;
}

export interface Home {
  needs: Need[];
  team: {
    employees: number;
    working: number;
    paused: number;
    needs_you: number;
    deployed: number;
    /** employees whose active plan has a team */
    teams?: number;
  };
  week: {
    /** This week's Monday 00:00 in the person's zone, as ISO UTC. */
    since: string;
    /** The same Monday as a plain local date, "YYYY-MM-DD", in the person's zone. */
    since_date: string;
    jobs_done: number;
    tests_passed: number;
    tests_total: number;
    versions_approved: number;
    reverts: number;
  };
  feed: FeedItem[];
}

/** Where "Hand something over" goes. */
export const HAND_OVER_HREF = "/delegate";

export const getHome = () => api<Home>("/api/home");

export function greeting(hour: number): "Good morning." | "Good afternoon." | "Good evening." {
  if (hour >= 5 && hour < 12) return "Good morning.";
  if (hour >= 12 && hour < 17) return "Good afternoon.";
  return "Good evening.";
}

const WORDS = ["", "One", "Two", "Three", "Four", "Five", "Six", "Seven", "Eight", "Nine"];

/** The headline in three parts: before, the words to emphasise, after. */
export function needsHeadlineParts(n: number): [string, string, string] {
  if (n <= 0) return ["You're ", "all caught up", "."];
  const count = n < 10 ? WORDS[n] : String(n);
  return n === 1 ? ["", `${count} thing`, " needs you."] : ["", `${count} things`, " need you."];
}

export function needsHeadline(n: number): string {
  return needsHeadlineParts(n).join("");
}

const plural = (n: number, one: string, many: string) => `${n} ${n === 1 ? one : many}`;

export function needLink(need: Need): { title: string; detail: string; href: string; cta: string } {
  switch (need.kind) {
    case "approvals":
      return {
        title: `${plural(need.count, "approval", "approvals")} waiting`,
        detail: "Your agents are waiting for your OK.",
        href: "/approvals",
        cta: "Review",
      };
    case "delegate": {
      const href = need.thread_id ? `/delegate/${need.thread_id}` : "/delegate";
      const asks = need.asks ?? 0;
      const oks = need.oks ?? (asks ? 0 : need.count);
      if (asks > 0 && oks > 0)
        return { title: "Delegate needs you", detail: "It has a question and an OK waiting for you.", href, cta: "Open" };
      if (asks > 0)
        return { title: "Delegate has a question for you", detail: "It carries on once you answer.", href, cta: "Open" };
      return { title: "Delegate is waiting for your OK", detail: "It won't go on until you say so.", href, cta: "Open" };
    }
    case "proposal":
      return {
        title: `${need.agent_name} has an improvement ready`,
        detail:
          need.total != null && need.passed != null
            ? `Passes ${need.passed} of ${need.total} saved tests.`
            : "It learned from your feedback.",
        href: `/agents/${need.agent_id}/learning`,
        cta: "Review",
      };
    case "connection":
      return {
        title: `${appName(need.app)} needs signing in again`,
        detail: need.label
          ? `Sign in to "${need.label}" again so your agents can use it.`
          : "Sign in again so your agents can use it.",
        href: "/connections",
        cta: "Open Connections",
      };
    case "memories":
      return {
        title: `${plural(need.count, "new memory", "new memories")} to check`,
        detail: "Keep what's right and remove what isn't.",
        href: "/memory",
        cta: "Open Memory",
      };
    case "stopped":
      return {
        title: `${need.agent_name} stopped`,
        detail: "Its last job ended with an error.",
        href: `/agents/${need.agent_id}`,
        cta: "Open",
      };
    case "notice":
      return {
        title: need.title,
        detail: need.body,
        href: need.agent_id ? `/agents/${need.agent_id}/learning` : "/agents",
        cta: "Open",
      };
  }
}

/** A notice is read once it is opened (fire and forget: Home reads it as read next time). */
export function openNotice(id: string | null | undefined): void {
  if (id) void markNoticeRead(id).catch(() => {});
}

export function teamLine(team: Home["team"], newResults = 0): string {
  const parts: string[] = [];
  if (team.employees) parts.push(plural(team.employees, "AI employee", "AI employees"));
  if (team.employees && team.teams) parts.push(plural(team.teams, "team", "teams"));
  if (team.working) parts.push(`${team.working} working`);
  if (team.paused) parts.push(`${team.paused} paused`);
  if (team.needs_you) parts.push(`${team.needs_you} ${team.needs_you === 1 ? "needs" : "need"} you`);
  if (team.employees && newResults) parts.push(`${newResults} with new results`);
  if (team.deployed) {
    const deployed = plural(team.deployed, "deployed agent", "deployed agents");
    parts.push(parts.length ? `and ${deployed}` : deployed);
  }
  return parts.length ? parts.join(" · ") : "No AI employees or deployed agents yet.";
}

export function feedText(item: Pick<FeedItem, "kind" | "agent_name" | "title" | "decided_via">): string {
  const name = item.agent_name || "An agent";
  if (item.decided_via && (item.kind === "approval_approved" || item.kind === "approval_rejected")) {
    const verb = item.kind === "approval_approved" ? "approved" : "declined";
    return `${item.agent_name ? `${item.agent_name}'s request` : "A request"} was ${verb} in ${item.decided_via}.`;
  }
  switch (item.kind) {
    case "job_done":
      return `${name} finished a job.`;
    case "job_error":
      return `${name} stopped on an error.`;
    case "proposal":
      return `${name} proposed an improvement.`;
    case "version":
      return `${name} has a new version.`;
    case "revert":
      return `${name} went back to an earlier version.`;
    case "approval_approved":
      return item.agent_name ? `You approved ${item.agent_name}'s request.` : "You approved a request.";
    case "approval_rejected":
      return item.agent_name ? `You declined ${item.agent_name}'s request.` : "You declined a request.";
    case "delegate_done":
      return item.title ? `Delegate finished “${item.title}”.` : "Delegate finished a task.";
    case "notice":
      return item.title || `${name} has news.`;
  }
}

/** Delegate's name in the feed (the API's `agent_name` for the Assistant). */
const DELEGATE = "Delegate";

const LEARNING_KINDS = new Set<string>(["proposal", "version", "revert", "notice"]);

export function feedHref(item: Pick<FeedItem, "kind" | "agent_id" | "agent_name" | "thread_id">): string {
  const task = item.thread_id ? `/delegate/${item.thread_id}` : "/delegate";
  if (item.kind === "delegate_done") return task;
  if (item.kind === "approval_approved" || item.kind === "approval_rejected")
    // Approvals doesn't list Delegate's OKs: they open in the task they were asked in.
    return item.thread_id || item.agent_name === DELEGATE ? task : "/approvals";
  if (!item.agent_id) return "/agents";
  // proposals and versions live in the agent's Learning (both kinds have one)
  if (LEARNING_KINDS.has(item.kind)) return `/agents/${item.agent_id}/learning`;
  return `/agents/${item.agent_id}`;
}
