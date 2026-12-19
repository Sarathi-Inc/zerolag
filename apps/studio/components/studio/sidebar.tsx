"use client";

import { useEffect, useState } from "react";
import Link from "next/link";
import { usePathname } from "next/navigation";
import { useTheme } from "next-themes";
import {
  Blocks,
  BookOpen,
  Building2,
  Bot,
  Brain,
  House,
  Layers,
  Moon,
  PanelLeftClose,
  PanelLeftOpen,
  Search,
  ShieldCheck,
  Sun,
  Zap,
  type LucideIcon,
} from "lucide-react";
import { Logo, LogoMark } from "./logo";
import { NavItem } from "./nav-item";
import { SpendMeter } from "./spend-meter";
import { UserMenu } from "./user-menu";
import { WorkspaceSwitcher } from "./workspace-switcher";
import { ChittanshMark } from "@/components/landing/chittansh-mark";
import { CHITTANSH_URL, ExternalLink } from "@/components/landing/links";
import { Button } from "@/components/ui/button";
import { Tooltip, TooltipContent, TooltipTrigger } from "@/components/ui/tooltip";
import { cn } from "@/lib/utils";
import { pendingCount } from "@/lib/approvals";
import { RECENT_THREADS, getThread, listThreads } from "@/lib/assistant";
import { DOT_LABEL, delegateDot, isAsking, readSeen, type DotState } from "@/lib/delegate";
import { getHome, type Need } from "@/lib/home";
import { onMemoryChanged, waitingCount } from "@/lib/memory";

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

/** What needs the person (Home's briefing), refreshed every 30 seconds and when memories change. */
function useHomeNeeds(): Need[] {
  const [needs, setNeeds] = useState<Need[]>([]);
  useEffect(() => {
    let live = true;
    const tick = () => getHome().then((h) => live && setNeeds(h.needs), () => {});
    void tick();
    const t = window.setInterval(tick, 30_000);
    // memories are one of Home's needs, so keep pace with the Memory badge
    const off = onMemoryChanged(tick);
    return () => {
      live = false;
      window.clearInterval(t);
      off();
    };
  }, []);
  return needs;
}

const DAY_MS = 24 * 60 * 60 * 1000;

/** The Delegate dot: amber while one of its OKs or questions waits, the accent while a task
 *  works, green when a task finished and wasn't opened here. Refreshed every 30 seconds and on
 *  navigation (opening a finished task marks it seen). */
function useDelegateDot(oksWaiting: number, asksWaiting: number, pathname: string): DotState | null {
  const [state, setState] = useState<DotState | null>(null);
  useEffect(() => {
    let live = true;
    const tick = async () => {
      try {
        const { threads } = await listThreads({ per: RECENT_THREADS });
        const since = new Date(Date.now() - DAY_MS).toISOString();
        const d = delegateDot(threads, oksWaiting, readSeen(), since, asksWaiting);
        let next: DotState | null = null;
        if (d?.state === "unseen" && d.threadId) {
          const t = await getThread(d.threadId);
          next = t.job?.status === "done" && !isAsking(t.job, t.messages) ? "done" : null;
        } else if (d) {
          next = d.state === "unseen" ? null : d.state;
        }
        if (live) setState(next);
      } catch {
        // the dot is a hint: keep what it showed
      }
    };
    void tick();
    const t = window.setInterval(() => void tick(), 30_000);
    return () => {
      live = false;
      window.clearInterval(t);
    };
  }, [oksWaiting, asksWaiting, pathname]);
  return state;
}

const DOT_TONE: Record<DotState, "accent" | "warning" | "success"> = {
  working: "accent",
  waiting: "warning",
  asking: "warning",
  done: "success",
};

/** Light ↔ dark; the label names what the click does. */
function ThemeSwitch({ collapsed }: { collapsed: boolean }) {
  const { resolvedTheme, setTheme } = useTheme();
  const dark = resolvedTheme === "dark";
  const label = dark ? "Switch to light theme" : "Switch to dark theme";
  const button = (
    <Button
      variant="tertiary"
      size="icon"
      onClick={() => setTheme(dark ? "light" : "dark")}
      aria-label={label}
      className="size-9 shrink-0 text-ink-3 hover:text-text"
    >
      {dark ? <Sun /> : <Moon />}
    </Button>
  );
  if (!collapsed) return button;
  return (
    <Tooltip>
      <TooltipTrigger asChild>{button}</TooltipTrigger>
      <TooltipContent side="right">{label}</TooltipContent>
    </Tooltip>
  );
}

/** The maker's credit, the Chittansh mark and a link out. */
function ChittanshCredit({ collapsed }: { collapsed: boolean }) {
  return (
    <ExternalLink
      href={CHITTANSH_URL}
      aria-label={collapsed ? "A Chittansh project" : undefined}
      className={cn(
        "inline-flex items-center gap-[7px] self-start rounded-md px-1.5 py-0.5 text-[11.5px] font-semibold text-ink-3 outline-none transition-colors hover:text-muted focus-visible:ring-2 focus-visible:ring-primary [&_.pc]:fill-saffron [&_.ring]:fill-primary [&_svg]:size-3.5 [&_svg]:shrink-0",
        collapsed && "self-center",
      )}
    >
      <ChittanshMark />
      {collapsed ? null : "A Chittansh project"}
    </ExternalLink>
  );
}

function isActive(pathname: string, href: string) {
  return pathname === href || pathname.startsWith(`${href}/`);
}

export function SidebarBody({
  collapsed = false,
  onToggle,
  onNavigate,
  onSearch,
}: {
  collapsed?: boolean;
  onToggle?: () => void;
  onNavigate?: () => void;
  /** opens the ⌘K palette */
  onSearch?: () => void;
}) {
  const pathname = usePathname();
  const needs = useHomeNeeds();
  const delegateNeed = needs.find((n) => n.kind === "delegate");
  const asksWaiting = delegateNeed?.kind === "delegate" ? (delegateNeed.asks ?? 0) : 0;
  const oksWaiting = delegateNeed?.kind === "delegate" ? (delegateNeed.oks ?? delegateNeed.count - asksWaiting) : 0;
  const dot = useDelegateDot(oksWaiting, asksWaiting, pathname);
  const pending = usePendingApprovals();
  const waitingMemories = useWaitingMemories();
  const item = (href: string, label: string, icon: LucideIcon, badge?: number, dotState?: DotState | null) => (
    <NavItem
      href={href}
      label={label}
      icon={icon}
      active={isActive(pathname, href)}
      collapsed={collapsed}
      badge={badge}
      dot={dotState ? { tone: DOT_TONE[dotState], label: DOT_LABEL[dotState] } : null}
      onNavigate={onNavigate}
    />
  );
  const search = (
    <button
      type="button"
      onClick={onSearch}
      aria-label={collapsed ? "Search or hand over" : undefined}
      aria-keyshortcuts="Meta+K Control+K"
      className={cn(
        "flex h-[38px] w-full items-center gap-2.5 rounded-[12px] pr-2 pl-3 text-left text-[13.5px] text-ink-3 shadow-[inset_0_0_0_1px_var(--border)] outline-none transition-colors hover:text-muted focus-visible:ring-2 focus-visible:ring-primary",
        collapsed && "justify-center px-0",
      )}
    >
      <Search className="size-4 shrink-0" aria-hidden="true" />
      {collapsed ? null : (
        <>
          <span className="flex-1">Search or hand over</span>
          <kbd aria-hidden="true" className="rounded-md bg-surface-muted px-1.5 py-1 font-mono text-[11px] leading-none text-ink-3">
            ⌘K
          </kbd>
        </>
      )}
    </button>
  );
  return (
    <div className="flex h-full flex-col gap-4 overflow-y-auto p-3 pt-4">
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
      {collapsed ? (
        <Tooltip>
          <TooltipTrigger asChild>{search}</TooltipTrigger>
          <TooltipContent side="right">Search or hand over</TooltipContent>
        </Tooltip>
      ) : (
        search
      )}
      <nav aria-label="Main" className="flex flex-col gap-0.5">
        {item("/home", "Home", House, needs.length)}
        {item("/delegate", "Delegate", Zap, undefined, dot)}
        {item("/approvals", "Approvals", ShieldCheck, pending)}
        {item("/agents", "AI employees", Bot)}
        {collapsed ? (
          <hr className="mx-2 my-2 border-border" />
        ) : (
          <p className="px-2.5 pt-4 pb-1.5 text-[11.5px] font-bold tracking-[0.08em] text-ink-3 uppercase">Library</p>
        )}
        {item("/knowledge", "Knowledge", BookOpen)}
        {item("/skills", "Skills", Layers)}
        {item("/memory", "Memory", Brain, waitingMemories)}
        {item("/connections", "Connections", Blocks)}
        {item("/organisation", "Organisation", Building2)}
      </nav>
      <div className="mt-auto flex flex-col gap-3">
        <SpendMeter collapsed={collapsed} active={isActive(pathname, "/usage")} onNavigate={onNavigate} />
        <div className={cn("flex items-center gap-1", collapsed && "flex-col")}>
          <UserMenu collapsed={collapsed} />
          <ThemeSwitch collapsed={collapsed} />
        </div>
        <ChittanshCredit collapsed={collapsed} />
      </div>
    </div>
  );
}
