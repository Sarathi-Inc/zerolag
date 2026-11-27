"use client";

import { ChevronsUpDown, LogOut, User } from "lucide-react";
import { useTheme } from "next-themes";
import { useRouter } from "next/navigation";
import {
  DropdownMenu,
  DropdownMenuContent,
  DropdownMenuItem,
  DropdownMenuLabel,
  DropdownMenuRadioGroup,
  DropdownMenuRadioItem,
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

export function UserMenu({ collapsed }: { collapsed: boolean }) {
  const router = useRouter();
  const { theme, setTheme } = useTheme();
  const { id, email } = useSession();
  const fullName = useStudio((s) => s.fullNames[id]);
  const clearFullNames = useStudio((s) => s.clearFullNames);
  const label = fullName || email;
  const initial = (label[0] ?? "?").toUpperCase();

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
          "flex h-12 w-full items-center gap-2.5 rounded-button px-2 text-[15px] font-medium text-text outline-none transition-colors hover:bg-surface-muted focus-visible:ring-2 focus-visible:ring-primary aria-expanded:bg-surface-muted",
          collapsed && "justify-center px-0",
        )}
      >
        <span className="flex size-8 shrink-0 items-center justify-center rounded-full bg-primary-soft text-[13px] font-semibold text-primary-ink">
          {initial}
        </span>
        {collapsed ? null : (
          <>
            <span className="min-w-0 flex-1 truncate text-left">{label}</span>
            <ChevronsUpDown className="size-4 shrink-0 text-muted" aria-hidden="true" />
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
        <DropdownMenuLabel>Theme</DropdownMenuLabel>
        <DropdownMenuRadioGroup value={theme ?? "system"} onValueChange={setTheme}>
          <DropdownMenuRadioItem value="light">Light</DropdownMenuRadioItem>
          <DropdownMenuRadioItem value="dark">Dark</DropdownMenuRadioItem>
          <DropdownMenuRadioItem value="system">System</DropdownMenuRadioItem>
        </DropdownMenuRadioGroup>
        <DropdownMenuSeparator />
        <DropdownMenuItem onSelect={leave}>
          <LogOut /> Sign out
        </DropdownMenuItem>
      </DropdownMenuContent>
    </DropdownMenu>
  );
}
