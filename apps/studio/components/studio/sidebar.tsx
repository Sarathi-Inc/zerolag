"use client";

import Link from "next/link";
import { usePathname } from "next/navigation";
import {
  BarChart3,
  Blocks,
  BookOpen,
  Bot,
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
  const item = (href: string, label: string, icon: typeof Bot, primary?: boolean) => (
    <NavItem
      href={href}
      label={label}
      icon={icon}
      active={isActive(pathname, href)}
      collapsed={collapsed}
      primary={primary}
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
        {item("/knowledge", "Knowledge", BookOpen)}
        {item("/templates", "Templates", LayoutTemplate)}
        {item("/integrations", "Integrations", Blocks)}
        <hr className="my-2 border-border" />
        {item("/usage", "Usage", BarChart3)}
        {item("/settings", "Settings", Settings)}
      </nav>
      <UserMenu collapsed={collapsed} />
    </div>
  );
}
