"use client";

import { useEffect, useState } from "react";
import Link from "next/link";
import { usePathname } from "next/navigation";
import {
  BarChart3,
  MessageSquare,
  Blocks,
  Globe,
  BookOpen,
  Brain,
  Bot,
  ShieldCheck,
  LayoutTemplate,
  PanelLeftClose,
  PanelLeftOpen,
  Plus,
  Settings,
} from "lucide-react";
import { Logo, LogoMark } from "./logo";
import { NavItem } from "./nav-item";
import { UserMenu } from "./user-menu";
import { WorkspaceSwitcher } from "./workspace-switcher";
import { Button } from "@/components/ui/button";
import { cn } from "@/lib/utils";
import { pendingCount } from "@/lib/approvals";
import { onMemoryChanged, waitingCount } from "@/lib/memory";
import { browserEnabled, showBrowserNav } from "@/lib/browser";
import { hasNewResults, lastOpened, listEmployees, type EmployeeSummary } from "@/lib/employees";

/** How many approvals are waiting, refreshed every 30 seconds. */
function usePendingApprovals(): number {
  const [n, setN] = useState(0);
  useEffect(() => {
    let live = true;
    const tick = () => pendingCount().then((c) => live && setN(c), () => {});
    void tick();
    const t = window.setInterval(tick, 30_000);
    return () => {
      live = false;
      window.clearInterval(t);
    };
  }, []);
  return n;
}

/** How many memories are waiting for an answer, refreshed every 30 seconds. */
function useWaitingMemories(): number {
  const [n, setN] = useState(0);
  useEffect(() => {
    let live = true;
    const tick = () => waitingCount().then((c) => live && setN(c), () => {});
    void tick();
    const t = window.setInterval(tick, 30_000);
    const off = onMemoryChanged(tick);
    return () => {
      live = false;
      window.clearInterval(t);
      off();
    };
  }, []);
  return n;
}

/** The AI employees, refreshed every 30 seconds, each marked when it has results the person
 *  hasn't opened since ("last opened" is kept in this browser). */
function useEmployees(pathname: string): { employee: EmployeeSummary; fresh: boolean }[] {
  const [all, setAll] = useState<EmployeeSummary[]>([]);
  useEffect(() => {
    let live = true;
    const tick = () => listEmployees().then((e) => live && setAll(e), () => {});
    void tick();
    const t = window.setInterval(tick, 30_000);
    return () => {
      live = false;
      window.clearInterval(t);
    };
  }, []);
  // An employee's page marks it opened, so its dot goes as soon as it's open.
  return all.map((e) => ({
    employee: e,
    fresh: !pathname.startsWith(`/agents/${e.agent_id}`) && hasNewResults(e, lastOpened(e.id)),
  }));
}

/** Each AI employee under Agents, with a dot for new results. */
export function EmployeeNavList({
  items,
  pathname,
  onNavigate,
}: {
  items: { employee: EmployeeSummary; fresh: boolean }[];
  pathname: string;
  onNavigate?: () => void;
}) {
  if (items.length === 0) return null;
  return (
    <ul aria-label="AI employees" className="ml-6 flex flex-col gap-0.5 border-l border-border pl-2">
      {items.map(({ employee: e, fresh }) => {
        const href = `/agents/${e.agent_id}`;
        const active = pathname === href || pathname.startsWith(`${href}/`);
        return (
          <li key={e.id}>
            <Link
              href={href}
              onClick={onNavigate}
              aria-current={active ? "page" : undefined}
              className={cn(
                "flex h-8 items-center gap-2 rounded-button px-2 text-[14px] outline-none transition-colors duration-150 focus-visible:ring-2 focus-visible:ring-primary",
                active ? "bg-primary-soft font-medium text-primary-ink" : "text-text hover:bg-surface-muted",
              )}
            >
              <span className="min-w-0 flex-1 truncate">{e.name}</span>
              {fresh ? (
                <span className="size-2 shrink-0 rounded-full bg-primary-solid">
                  <span className="sr-only">New results</span>
                </span>
              ) : null}
            </Link>
          </li>
        );
      })}
    </ul>
  );
}

/** Whether browser use is set up (the Browser item is hidden until it is). */
function useBrowserEnabled(): boolean {
  const [on, setOn] = useState(false);
  useEffect(() => {
    let live = true;
    browserEnabled().then((e) => live && setOn(e), () => {});
    return () => {
      live = false;
    };
  }, []);
  return showBrowserNav(on);
}

function isActive(pathname: string, href: string) {
  if (href === "/agents") return pathname === "/agents" || (pathname.startsWith("/agents/") && !pathname.startsWith("/agents/new"));
  return pathname === href || pathname.startsWith(`${href}/`);
}

export function SidebarBody({
  collapsed = false,
  onToggle,
  onNavigate,
}: {
  collapsed?: boolean;
  onToggle?: () => void;
  onNavigate?: () => void;
}) {
  const pathname = usePathname();
  const pending = usePendingApprovals();
  const waitingMemories = useWaitingMemories();
  const browser = useBrowserEnabled();
  const employees = useEmployees(pathname);
  const anyFresh = employees.some((e) => e.fresh);
  const item = (href: string, label: string, icon: typeof Bot, primary?: boolean, badge?: number, dot?: boolean) => (
    <NavItem
      href={href}
      label={label}
      icon={icon}
      active={isActive(pathname, href)}
      collapsed={collapsed}
      primary={primary}
      badge={badge}
      dot={dot}
      onNavigate={onNavigate}
    />
  );
  return (
    <div className="flex h-full flex-col gap-4 p-3">
      <div className={cn("flex items-center gap-1", collapsed ? "flex-col" : "justify-between pl-1")}>
        <Link
          href="/home"
          onClick={onNavigate}
          aria-label={collapsed ? "Zerolag" : undefined}
          className="rounded-button p-1 outline-none focus-visible:ring-2 focus-visible:ring-primary"
        >
          {collapsed ? <LogoMark /> : <Logo stacked />}
        </Link>
        {onToggle ? (
          <Button
            variant="tertiary"
            size="icon"
            onClick={onToggle}
            aria-label={collapsed ? "Expand sidebar" : "Collapse sidebar"}
            className="size-8 text-muted"
          >
            {collapsed ? <PanelLeftOpen /> : <PanelLeftClose />}
          </Button>
        ) : null}
      </div>
      <WorkspaceSwitcher collapsed={collapsed} />
      <nav aria-label="Main" className="flex flex-1 flex-col gap-1">
        {item("/assistant", "Assistant", MessageSquare)}
        {item("/agents/new", "New agent", Plus, true)}
        {item("/agents", "Agents", Bot, false, undefined, collapsed && anyFresh)}
        {collapsed ? null : <EmployeeNavList items={employees} pathname={pathname} onNavigate={onNavigate} />}
        {item("/approvals", "Approvals", ShieldCheck, false, pending)}
        {browser ? item("/browser", "Browser", Globe) : null}
        {item("/knowledge", "Knowledge", BookOpen)}
        {item("/memory", "Memory", Brain, false, waitingMemories)}
        {item("/templates", "Templates", LayoutTemplate)}
        {item("/integrations", "Connections", Blocks)}
        <hr className="my-2 border-border" />
        {item("/usage", "Usage", BarChart3)}
        {item("/settings", "Settings", Settings)}
      </nav>
      <UserMenu collapsed={collapsed} />
    </div>
  );
}
