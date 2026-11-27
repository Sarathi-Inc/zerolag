"use client";

import { useState } from "react";
import Link from "next/link";
import { Menu } from "lucide-react";
import { Notifications } from "./notifications";
import { SidebarBody } from "./sidebar";
import { Logo } from "./logo";
import { Button } from "@/components/ui/button";
import { Sheet, SheetContent, SheetDescription, SheetTitle, SheetTrigger } from "@/components/ui/sheet";
import { useStudio } from "@/lib/store";
import { cn } from "@/lib/utils";

export function AppShell({ children }: { children: React.ReactNode }) {
  const collapsed = useStudio((s) => s.sidebarCollapsed);
  const setCollapsed = useStudio((s) => s.setSidebarCollapsed);
  const [open, setOpen] = useState(false);

  return (
    <div className="flex min-h-screen flex-1">
      <aside
        data-testid="sidebar"
        className={cn(
          "sticky top-0 hidden h-screen shrink-0 border-r border-border bg-surface transition-[width] duration-200 motion-reduce:transition-none md:block",
          collapsed ? "w-[68px]" : "w-60",
        )}
      >
        <SidebarBody collapsed={collapsed} onToggle={() => setCollapsed(!collapsed)} />
      </aside>
      <div className="flex min-w-0 flex-1 flex-col">
        <div className="flex h-14 items-center gap-2 px-4 md:justify-end md:px-6 xl:px-8">
          <Sheet open={open} onOpenChange={setOpen}>
            <SheetTrigger asChild>
              <Button variant="tertiary" size="icon" aria-label="Open menu" className="md:hidden">
                <Menu />
              </Button>
            </SheetTrigger>
            <SheetContent side="left" className="w-72 p-0" showCloseButton={false}>
              <SheetTitle className="sr-only">Navigation</SheetTitle>
              <SheetDescription className="sr-only">Main navigation for Zerolag Agent Studio</SheetDescription>
              <SidebarBody onNavigate={() => setOpen(false)} />
            </SheetContent>
          </Sheet>
          <Link href="/home" className="flex-1 rounded-button p-1 outline-none focus-visible:ring-2 focus-visible:ring-primary md:hidden">
            <Logo collapsed />
          </Link>
          <Notifications />
        </div>
        <main className="flex-1 px-4 pb-8 md:px-6 xl:px-8">{children}</main>
      </div>
    </div>
  );
}
