"use client";

import { useEffect, useRef } from "react";
import Link from "next/link";
import { cn } from "@/lib/utils";

export const AGENT_TABS = [
  { slug: "overview", label: "Overview", path: "" },
  { slug: "test", label: "Test", path: "/test" },
  { slug: "knowledge", label: "Knowledge", path: "/knowledge" },
  { slug: "tools", label: "Tools", path: "/tools" },
  { slug: "browser", label: "Browser", path: "/browser" },
  { slug: "skills", label: "Skills", path: "/skills" },
  { slug: "memory", label: "Memory", path: "/memory" },
  { slug: "schedule", label: "Schedule", path: "/schedule" },
  { slug: "activity", label: "Activity", path: "/activity" },
  { slug: "versions", label: "Versions", path: "/versions" },
  { slug: "changes", label: "Changes", path: "/changes" },
  { slug: "feedback", label: "Feedback", path: "/feedback" },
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

/** The tabs an agent shows: an AI employee's own set, or the agent tabs. */
export function tabsFor(employee: boolean): readonly AgentTab[] {
  return employee ? EMPLOYEE_TABS : AGENT_TABS;
}

/** The path of a tab for this kind of agent, or null when it has no such tab. */
export function tabPath(slug: AgentTabSlug, employee: boolean): string | null {
  return tabsFor(employee).find((t) => t.slug === slug)?.path ?? null;
}

/**
 * Where opening an agent lands: an AI employee always opens on its chat; another agent on
 * the tab used last (when it has that tab).
 */
export function landingTab(employee: boolean, last: string | undefined): AgentTabSlug {
  if (employee || !isTabSlug(last) || tabPath(last, false) === null) return "overview";
  return last;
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

/** Retired tabs no agent has any more (they were an employee's): another agent opens its first view. */
const RETIRED = new Set(["permissions", "settings"]);

/**
 * Where a URL under /agents/[id] must go instead, or null to stay: an AI employee's old tab goes
 * to its new home (Settings is global), and a tab this kind of agent doesn't have (an
 * employee's Deploy, an agent's Role) goes to its first view. Bookmarks keep working.
 */
export function redirectFor(pathname: string, agentId: string, employee: boolean): string | null {
  const base = `/agents/${agentId}`;
  const seg = pathname.slice(base.length).split("/")[1];
  if (!seg) return null;
  if (employee && Object.hasOwn(EMPLOYEE_MOVED, seg)) {
    const to = EMPLOYEE_MOVED[seg];
    return to === "/settings" ? to : `${base}${to}`;
  }
  if (isTabSlug(seg)) return tabPath(seg, employee) === null ? base : null;
  return RETIRED.has(seg) ? base : null;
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

/** What an agent's first view (its Overview path) shows: an AI employee's chat, a project's
 *  overview, or a sample agent's. */
export function overviewView(hasProject: boolean, isEmployee: boolean): "chat" | "project" | "sample" {
  if (hasProject && isEmployee) return "chat";
  return hasProject ? "project" : "sample";
}
