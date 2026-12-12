"use client";

import { ChevronsUpDown, LogOut, User } from "lucide-react";
import { useRouter } from "next/navigation";
import {
  DropdownMenu,
  DropdownMenuContent,
  DropdownMenuItem,
  DropdownMenuLabel,
  DropdownMenuSeparator,
  DropdownMenuTrigger,
} from "@/components/ui/dropdown-menu";
import { Tooltip, TooltipContent, TooltipTrigger } from "@/components/ui/tooltip";
import { toast } from "sonner";
import { ApiError } from "@/lib/api";
import { signOut } from "@/lib/data/auth";
import { useStudio } from "@/lib/store";
import { cn } from "@/lib/utils";
import { useSession } from "./session";

/** Up to two initials: from the full name when there is one, else the email's first letter. */
export function initialsOf(fullName: string | undefined, email: string): string {
  const words = (fullName ?? "").trim().split(/\s+/).filter(Boolean);
  if (words.length >= 2) return (words[0][0] + words[words.length - 1][0]).toUpperCase();
  if (words.length === 1) return words[0][0].toUpperCase();
  return (email[0] ?? "?").toUpperCase();
}

/** The person in the sidebar's footer: who's signed in, Profile (Settings) and Sign out. */
export function UserMenu({ collapsed }: { collapsed: boolean }) {
  const router = useRouter();
  const { id, email } = useSession();
  const fullName = useStudio((s) => s.fullNames[id]);
  const clearFullNames = useStudio((s) => s.clearFullNames);
  const label = fullName || email;
  const initials = initialsOf(fullName, email);

  async function leave() {
    try {
      await signOut();
    } catch (err) {
      // 401 means the session was already gone; anything else keeps the user here.
      if (!(err instanceof ApiError && err.status === 401)) {
        toast("Couldn't sign out. Try again.");
        return;
      }
    }
    clearFullNames();
    router.push("/sign-in");
  }
  const trigger = (
    <DropdownMenuTrigger asChild>
      <button
        type="button"
        aria-label={collapsed ? label : undefined}
        className={cn(
          "flex h-11 min-w-0 flex-1 items-center gap-2.5 rounded-[12px] px-1.5 text-text outline-none transition-colors hover:bg-surface-muted focus-visible:ring-2 focus-visible:ring-primary aria-expanded:bg-surface-muted",
          collapsed && "flex-none justify-center px-0",
        )}
      >
        <span className="flex size-8 shrink-0 items-center justify-center rounded-full bg-primary-soft text-[12.5px] font-semibold text-primary-ink">
          {initials}
        </span>
        {collapsed ? null : (
          <>
            <span className="grid min-w-0 flex-1 text-left leading-tight">
              <b className="truncate text-[13.5px] font-semibold">{label}</b>
              {fullName ? <small className="truncate text-[12px] text-ink-3">{email}</small> : null}
            </span>
            <ChevronsUpDown className="size-4 shrink-0 text-ink-3" aria-hidden="true" />
          </>
        )}
      </button>
    </DropdownMenuTrigger>
  );
  return (
    <DropdownMenu>
      {collapsed ? (
        <Tooltip>
          <TooltipTrigger asChild>{trigger}</TooltipTrigger>
          <TooltipContent side="right">{label}</TooltipContent>
        </Tooltip>
      ) : (
        trigger
      )}
      <DropdownMenuContent align="start" side="top" className="w-56">
        <DropdownMenuLabel className="truncate font-normal text-muted">{email}</DropdownMenuLabel>
        <DropdownMenuItem onSelect={() => router.push("/settings")}>
          <User /> Profile
        </DropdownMenuItem>
        <DropdownMenuSeparator />
        <DropdownMenuItem onSelect={leave}>
          <LogOut /> Sign out
        </DropdownMenuItem>
      </DropdownMenuContent>
    </DropdownMenu>
  );
}
