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
 * An AI employee's workspace: its chat is the default view (the Overview path), and it has no
 * Deploy tab, since an employee has no endpoints. Changes and Feedback work as for agents: rate
 * its answers, improve its learned rules, revert.
 */
export const EMPLOYEE_TABS = [
  { slug: "overview", label: "Chat", path: "" },
  { slug: "role", label: "Role", path: "/role" },
  { slug: "schedule", label: "Routines", path: "/schedule" },
  { slug: "permissions", label: "Permissions", path: "/permissions" },
  { slug: "changes", label: "Changes", path: "/changes" },
  { slug: "feedback", label: "Feedback", path: "/feedback" },
  { slug: "settings", label: "Settings", path: "/settings" },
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
