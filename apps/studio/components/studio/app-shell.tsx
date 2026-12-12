"use client";

import { useEffect, useState } from "react";
import Link from "next/link";
import { Menu, Search } from "lucide-react";
import { CommandPalette } from "./command-palette";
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
  const [palette, setPalette] = useState(false);

  // ⌘K / Ctrl+K opens the palette from anywhere (and closes it again).
  useEffect(() => {
    const onKey = (e: KeyboardEvent) => {
      if ((e.metaKey || e.ctrlKey) && !e.altKey && !e.shiftKey && e.key.toLowerCase() === "k") {
        e.preventDefault();
        setOpen(false);
        setPalette((p) => !p);
      }
    };
    window.addEventListener("keydown", onKey);
    return () => window.removeEventListener("keydown", onKey);
  }, []);

  return (
    <div className="flex min-h-screen flex-1">
      <aside
        data-testid="sidebar"
        className={cn(
          "sticky top-0 hidden h-screen shrink-0 border-r border-border bg-surface transition-[width] duration-200 motion-reduce:transition-none md:block",
          collapsed ? "w-[68px]" : "w-60",
        )}
      >
        <SidebarBody collapsed={collapsed} onToggle={() => setCollapsed(!collapsed)} onSearch={() => setPalette(true)} />
      </aside>
      <div className="flex min-w-0 flex-1 flex-col">
        <div className="flex h-14 items-center gap-2 px-4 md:hidden">
          <Sheet open={open} onOpenChange={setOpen}>
            <SheetTrigger asChild>
              <Button variant="tertiary" size="icon" aria-label="Open menu">
                <Menu />
              </Button>
            </SheetTrigger>
            <SheetContent side="left" className="w-72 p-0" showCloseButton={false}>
              <SheetTitle className="sr-only">Navigation</SheetTitle>
              <SheetDescription className="sr-only">Main navigation for Zerolag</SheetDescription>
              <SidebarBody
                onNavigate={() => setOpen(false)}
                onSearch={() => {
                  setOpen(false);
                  setPalette(true);
                }}
              />
            </SheetContent>
          </Sheet>
          <Link href="/home" className="flex-1 rounded-button p-1 outline-none focus-visible:ring-2 focus-visible:ring-primary">
            <Logo collapsed />
          </Link>
          <Button variant="tertiary" size="icon" aria-label="Search or hand over" onClick={() => setPalette(true)}>
            <Search />
          </Button>
        </div>
        <CommandPalette open={palette} onOpenChange={setPalette} />
        <main className="flex-1 px-4 pb-8 md:px-6 md:pt-14 xl:px-8">{children}</main>
      </div>
    </div>
  );
}
