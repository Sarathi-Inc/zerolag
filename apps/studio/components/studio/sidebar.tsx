"use client";

import { useEffect, useState } from "react";
import Link from "next/link";
import { usePathname } from "next/navigation";
import {
  BarChart3,
  Blocks,
  BookOpen,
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
  const item = (href: string, label: string, icon: typeof Bot, primary?: boolean, badge?: number) => (
    <NavItem
      href={href}
      label={label}
      icon={icon}
      active={isActive(pathname, href)}
      collapsed={collapsed}
      primary={primary}
      badge={badge}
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
        {item("/agents/new", "New agent", Plus, true)}
        {item("/agents", "Agents", Bot)}
        {item("/approvals", "Approvals", ShieldCheck, false, pending)}
        {item("/knowledge", "Knowledge", BookOpen)}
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
