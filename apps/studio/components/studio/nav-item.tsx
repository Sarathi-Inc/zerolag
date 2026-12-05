"use client";

import Link from "next/link";
import type { LucideIcon } from "lucide-react";
import { Tooltip, TooltipContent, TooltipTrigger } from "@/components/ui/tooltip";
import { cn } from "@/lib/utils";

export function NavItem({
  href,
  label,
  icon: Icon,
  active,
  collapsed,
  primary,
  badge,
  dot,
  onNavigate,
}: {
  href: string;
  label: string;
  icon: LucideIcon;
  active: boolean;
  collapsed: boolean;
  primary?: boolean;
  /** a count shown beside the label (hidden when 0) */
  badge?: number;
  /** something new to look at (an AI employee's results), when there's no count */
  dot?: boolean;
  onNavigate?: () => void;
}) {
  const link = (
    <Link
      href={href}
      aria-current={active ? "page" : undefined}
      aria-label={collapsed ? label : undefined}
      onClick={onNavigate}
      className={cn(
        "relative flex h-10 items-center gap-3 rounded-button px-3 text-[15px] font-medium outline-none transition-colors duration-150 focus-visible:ring-2 focus-visible:ring-primary",
        collapsed && "justify-center px-0",
        active
          ? "bg-primary-soft text-primary-ink"
          : "text-text hover:bg-surface-muted",
        primary && !active && "text-primary-ink",
      )}
    >
      <Icon className="size-[18px] shrink-0" aria-hidden="true" />
      {collapsed ? null : <span className="truncate">{label}</span>}
      {badge ? (
        <span
          className={cn(
            "ml-auto inline-flex h-5 min-w-5 items-center justify-center rounded-full bg-primary-solid px-1.5 text-xs font-semibold text-primary-foreground",
            collapsed && "absolute top-1 right-1 ml-0 h-4 min-w-4 px-1 text-[10px]",
          )}
        >
          <span aria-hidden="true">{badge > 99 ? "99+" : badge}</span>
          <span className="sr-only">{badge} waiting</span>
        </span>
      ) : dot ? (
        <span
          className={cn(
            "ml-auto size-2 shrink-0 rounded-full bg-primary-solid",
            collapsed && "absolute top-1.5 right-1.5 ml-0",
          )}
        >
          <span className="sr-only">New results</span>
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
