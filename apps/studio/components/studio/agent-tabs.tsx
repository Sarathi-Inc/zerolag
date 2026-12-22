"use client";

import { useEffect, useRef } from "react";
import Link from "next/link";
import { cn } from "@/lib/utils";

/**
 * A deployed agent's workspace: Try (a private session with it, the default view), Runs (its
 * runs with their ratings), Learning (versions with Go back, saved tests, the feedback inbox and
 * the improver), Setup (its plan, the knowledge it reads, its tools and, for a chat agent, whether
 * it remembers each of its users) and Deploy.
 */
export const AGENT_TABS = [
  { slug: "try", label: "Try", path: "/try" },
  { slug: "runs", label: "Runs", path: "/runs" },
  { slug: "learning", label: "Learning", path: "/learning" },
  { slug: "setup", label: "Setup", path: "/setup" },
  { slug: "deploy", label: "Deploy", path: "/deploy" },
] as const;

/**
 * An AI employee's workspace: Work (its chat with every routine run, the default view), Role
 * (what it does: its job, routines, apps, what it asks first, its rules and knowledge) and
 * Learning (a waiting proposal, versions with Go back, saved tests and the feedback inbox). It
 * has no Deploy tab, since an employee has no endpoints.
 */
export const EMPLOYEE_TABS = [
  { slug: "overview", label: "Work", path: "" },
  { slug: "role", label: "Role", path: "/role" },
  { slug: "learning", label: "Learning", path: "/learning" },
] as const;

export type AgentTabSlug = (typeof AGENT_TABS)[number]["slug"] | (typeof EMPLOYEE_TABS)[number]["slug"];
export type AgentTab = { slug: AgentTabSlug; label: string; path: string };

const ALL_TABS: readonly AgentTab[] = [...AGENT_TABS, ...EMPLOYEE_TABS];

export function isTabSlug(s: string | undefined): s is AgentTabSlug {
  return ALL_TABS.some((t) => t.slug === s);
}

/** Tabs only the owner has: an editor never sees the owner's real runs or the deployment. */
const OWNER_ONLY_TABS: readonly AgentTabSlug[] = ["runs", "deploy"];

/** The tabs an agent shows: an AI employee's own set, or the agent tabs (without the owner-only
 *  ones for a co-editor). */
export function tabsFor(employee: boolean, editor = false): readonly AgentTab[] {
  const all = employee ? EMPLOYEE_TABS : AGENT_TABS;
  return editor ? all.filter((t) => !OWNER_ONLY_TABS.includes(t.slug)) : all;
}

/** The path of a tab for this kind of agent, or null when it has no such tab (`editor`: a
 *  co-editor has no Runs or Deploy). */
export function tabPath(slug: AgentTabSlug, employee: boolean, editor = false): string | null {
  return tabsFor(employee, editor).find((t) => t.slug === slug)?.path ?? null;
}

/**
 * Where opening an agent lands: an AI employee always opens on its chat; another agent on
 * the tab used last (when the reader has that tab: a co-editor has no Runs or Deploy), else Try.
 */
export function landingTab(employee: boolean, last: string | undefined, editor = false): AgentTabSlug {
  if (employee) return "overview";
  // a tab remembered from before the redesign lands on its new home (Activity on Runs)
  const moved = last !== undefined && Object.hasOwn(AGENT_MOVED, last) ? AGENT_MOVED[last].slice(1) : last;
  if (!isTabSlug(moved) || tabPath(moved, false, editor) === null) return "try";
  return moved;
}

/** The tab for a pathname under /agents/[id]. */
export function tabFromPath(pathname: string, agentId: string): AgentTabSlug {
  const rest = pathname.slice(`/agents/${agentId}`.length).split("/")[1];
  return isTabSlug(rest) ? rest : "overview";
}

/** Where an AI employee's old tab URLs moved: Routines and Permissions into Role, Changes and
 *  Feedback into Learning, and its Settings (the time zone) to the global Settings page. */
export const EMPLOYEE_MOVED: Readonly<Record<string, string>> = {
  schedule: "/role",
  permissions: "/role",
  changes: "/learning",
  feedback: "/learning",
  settings: "/settings",
};

/** Where an agent's old tab URLs moved: Test is Try, Activity is Runs, Versions, Changes and
 *  Feedback are in Learning, and its plan, knowledge, tools and memory (and the old Browser,
 *  Skills and Schedule placeholders) are in Setup; its Skills section holds the skills it loads. */
export const AGENT_MOVED: Readonly<Record<string, string>> = {
  test: "/try",
  activity: "/runs",
  versions: "/learning",
  changes: "/learning",
  feedback: "/learning",
  knowledge: "/setup",
  tools: "/setup",
  memory: "/setup",
  browser: "/setup",
  skills: "/setup",
  schedule: "/setup",
};

/**
 * Where a URL under /agents/[id] must go instead, or null to stay: an old tab goes to its new
 * home (an employee's Settings is global), and a tab this kind of agent doesn't have (an
 * employee's Deploy or Try, an agent's Role, a co-editor's Runs or Deploy) goes to its first
 * view. Bookmarks keep working.
 */
export function redirectFor(pathname: string, agentId: string, employee: boolean, editor = false): string | null {
  const base = `/agents/${agentId}`;
  const first = employee ? base : `${base}/try`;
  const seg = pathname.slice(base.length).split("/")[1];
  if (!seg) return null;
  const moved = employee ? EMPLOYEE_MOVED : AGENT_MOVED;
  if (Object.hasOwn(moved, seg)) {
    const to = moved[seg];
    if (to === "/settings") return to;
    // an old tab whose new home the reader doesn't have (Activity is Runs) goes to the first view
    const home = to.slice(1);
    return isTabSlug(home) && tabPath(home, employee, editor) === null ? first : `${base}${to}`;
  }
  if (isTabSlug(seg)) return tabPath(seg, employee, editor) === null ? first : null;
  // the other kind's old tabs
  return Object.hasOwn(EMPLOYEE_MOVED, seg) || Object.hasOwn(AGENT_MOVED, seg) ? first : null;
}

export function AgentTabs({
  agentId,
  active,
  tabs = AGENT_TABS,
}: {
  agentId: string;
  active: AgentTabSlug;
  tabs?: readonly AgentTab[];
}) {
  const listRef = useRef<HTMLDivElement>(null);

  // On narrow screens keep the active tab in view, without scrolling the page.
  useEffect(() => {
    const list = listRef.current;
    const el = list?.querySelector<HTMLElement>('[aria-current="page"]');
    if (!list || !el) return;
    const left = el.offsetLeft - (list.clientWidth - el.offsetWidth) / 2;
    list.scrollLeft = Math.max(0, left);
  }, [active]);

  return (
    <div className="border-b border-border">
      <nav
        ref={listRef}
        aria-label="Agent sections"
        className="-mb-px flex overflow-x-auto [scrollbar-width:none] [&::-webkit-scrollbar]:hidden"
      >
        {tabs.map((t) => {
          const selected = t.slug === active;
          return (
            <Link
              key={t.slug}
              aria-current={selected ? "page" : undefined}
              href={`/agents/${agentId}${t.path}`}
              className={cn(
                "shrink-0 border-b-2 px-3 py-3 text-[15px] transition-colors duration-150 focus-visible:ring-2 focus-visible:ring-primary focus-visible:outline-none focus-visible:ring-inset",
                selected
                  ? "border-primary font-medium text-primary-ink"
                  : "border-transparent text-muted hover:text-text",
              )}
            >
              {t.label}
            </Link>
          );
        })}
      </nav>
    </div>
  );
}

/** What an agent's first view (its bare path) shows: an AI employee's chat; any other agent
 *  is sent on to its landing tab. */
export function overviewView(isEmployee: boolean): "chat" | "landing" {
  return isEmployee ? "chat" : "landing";
}
