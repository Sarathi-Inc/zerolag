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
  { slug: "deploy", label: "Deploy", path: "/deploy" },
] as const;

export type AgentTabSlug = (typeof AGENT_TABS)[number]["slug"];

export function isTabSlug(s: string | undefined): s is AgentTabSlug {
  return AGENT_TABS.some((t) => t.slug === s);
}

/** The tab for a pathname under /agents/[id]. */
export function tabFromPath(pathname: string, agentId: string): AgentTabSlug {
  const rest = pathname.slice(`/agents/${agentId}`.length).split("/")[1];
  return isTabSlug(rest) ? rest : "overview";
}

export function AgentTabs({ agentId, active }: { agentId: string; active: AgentTabSlug }) {
  const listRef = useRef<HTMLDivElement>(null);

  // On narrow screens keep the active tab in view, without scrolling the page.
  useEffect(() => {
    const list = listRef.current;
    const el = list?.querySelector<HTMLElement>('[aria-selected="true"]');
    if (!list || !el) return;
    const left = el.offsetLeft - (list.clientWidth - el.offsetWidth) / 2;
    list.scrollLeft = Math.max(0, left);
  }, [active]);

  return (
    <div className="border-b border-border">
      <div
        ref={listRef}
        role="tablist"
        aria-label="Agent sections"
        className="-mb-px flex overflow-x-auto [scrollbar-width:none] [&::-webkit-scrollbar]:hidden"
      >
        {AGENT_TABS.map((t) => {
          const selected = t.slug === active;
          return (
            <Link
              key={t.slug}
              role="tab"
              aria-selected={selected}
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
      </div>
    </div>
  );
}
