"use client";

import Link from "next/link";
import type { LucideIcon } from "lucide-react";
import { Tooltip, TooltipContent, TooltipTrigger } from "@/components/ui/tooltip";
import { cn } from "@/lib/utils";

const DOT_TONE = {
  accent: "bg-primary motion-safe:animate-pulse",
  warning: "bg-warning",
  success: "bg-success",
} as const;

export function NavItem({
  href,
  label,
  icon: Icon,
  active,
  collapsed,
  badge,
  dot,
  onNavigate,
}: {
  href: string;
  label: string;
  icon: LucideIcon;
  active: boolean;
  collapsed: boolean;
  /** a count beside the label (hidden when 0); a dot when collapsed */
  badge?: number;
  /** a status dot instead of a count: its colour and the words it stands for */
  dot?: { tone: "accent" | "warning" | "success"; label: string } | null;
  onNavigate?: () => void;
}) {
  const link = (
    <Link
      href={href}
      aria-current={active ? "page" : undefined}
      aria-label={collapsed ? (badge ? `${label}, ${badge} waiting` : dot ? `${label}, ${dot.label}` : label) : undefined}
      onClick={onNavigate}
      className={cn(
        "relative flex min-h-9 items-center gap-2.5 rounded-[10px] px-2.5 text-[14px] outline-none transition-colors duration-150 focus-visible:ring-2 focus-visible:ring-primary",
        collapsed && "justify-center px-0",
        active
          ? "bg-surface font-semibold text-text shadow-[0_0_0_1px_var(--border),0_1px_2px_rgb(17_17_18/0.05)]"
          : "font-medium text-muted hover:bg-surface-muted hover:text-text",
      )}
    >
      <Icon className="size-[18px] shrink-0" aria-hidden="true" />
      {collapsed ? null : <span data-nav-label className="truncate">{label}</span>}
      {badge && !collapsed ? (
        <span className="ml-auto inline-flex h-5 min-w-5 items-center justify-center rounded-full bg-primary px-1.5 text-[11.5px] font-bold text-primary-foreground">
          <span aria-hidden="true">{badge > 99 ? "99+" : badge}</span>
          <span className="sr-only">{badge} waiting</span>
        </span>
      ) : badge ? (
        <span
          className={cn(
            "ml-auto size-2 shrink-0 rounded-full bg-primary",
            collapsed && "absolute top-1.5 right-1.5 ml-0",
          )}
        >
          <span className="sr-only">{badge} waiting</span>
        </span>
      ) : dot ? (
        <span
          data-nav-dot={dot.tone}
          className={cn(
            "ml-auto size-2 shrink-0 rounded-full",
            DOT_TONE[dot.tone],
            collapsed && "absolute top-1.5 right-1.5 ml-0",
          )}
        >
          {collapsed ? null : <span className="sr-only">, {dot.label}</span>}
        </span>
      ) : null}
    </Link>
  );
  if (!collapsed) return link;
  return (
    <Tooltip>
      <TooltipTrigger asChild>{link}</TooltipTrigger>
      <TooltipContent side="right">{label}</TooltipContent>
    </Tooltip>
  );
}
