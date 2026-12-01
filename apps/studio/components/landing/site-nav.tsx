"use client";

import Link from "next/link";
import { ChevronDown, Menu } from "lucide-react";
import { Logo } from "@/components/studio/logo";
import { Button } from "@/components/ui/button";
import {
  DropdownMenu,
  DropdownMenuContent,
  DropdownMenuItem,
  DropdownMenuTrigger,
} from "@/components/ui/dropdown-menu";
import { Sheet, SheetContent, SheetDescription, SheetTitle, SheetTrigger, SheetClose } from "@/components/ui/sheet";

const menus = [
  {
    label: "Product",
    items: [
      { label: "Capabilities", href: "#capabilities" },
      { label: "How it works", href: "#how-it-works" },
      { label: "API, MCP and A2A", href: "#own" },
    ],
  },
  {
    label: "Solutions",
    items: [
      { label: "Connect your data", href: "#capabilities" },
      { label: "Build an AI employee", href: "#how-it-works" },
    ],
  },
  {
    label: "Resources",
    items: [
      { label: "How it works", href: "#how-it-works" },
      { label: "Pricing", href: "#pricing" },
    ],
  },
];

export function SiteNav() {
  return (
    <header className="sticky top-3 z-50 px-3 md:px-4">
      <div className="mx-auto flex h-[60px] w-full max-w-[1168px] items-center justify-between gap-6 rounded-[18px] border border-border/70 bg-background/70 pr-2.5 pl-4 shadow-[0_1px_0_rgb(255_255_255/0.6)_inset,0_10px_30px_-12px_rgb(31_32_39/0.12)] backdrop-blur-xl backdrop-saturate-150 md:pl-5 dark:shadow-[0_10px_30px_-12px_rgb(0_0_0/0.6)]">
        <Link href="/" aria-label="Zerolag home" className="rounded-button outline-none focus-visible:ring-2 focus-visible:ring-primary">
          <Logo />
        </Link>

        <nav aria-label="Site" className="hidden flex-1 items-center justify-between lg:flex">
          <ul className="mx-auto flex items-center gap-1">
            {menus.map((m) => (
              <li key={m.label}>
                <DropdownMenu>
                  <DropdownMenuTrigger asChild>
                    <Button variant="tertiary" className="group/trigger">
                      {m.label}
                      <ChevronDown className="size-4 transition-transform duration-150 group-aria-expanded/trigger:rotate-180" aria-hidden="true" />
                    </Button>
                  </DropdownMenuTrigger>
                  <DropdownMenuContent align="start">
                    {m.items.map((i) => (
                      <DropdownMenuItem key={i.label} asChild>
                        <a href={i.href}>{i.label}</a>
                      </DropdownMenuItem>
                    ))}
                  </DropdownMenuContent>
                </DropdownMenu>
              </li>
            ))}
            <li>
              <Button variant="tertiary" asChild>
                <a href="#pricing">Pricing</a>
              </Button>
            </li>
          </ul>
          <div className="flex items-center gap-3">
            <Button variant="secondary" asChild>
              <Link href="/sign-in">Log in</Link>
            </Button>
            <Button asChild>
              <Link href="/sign-up">
                Get started <span aria-hidden="true">→</span>
              </Link>
            </Button>
          </div>
        </nav>

        <Sheet>
          <SheetTrigger asChild>
            <Button variant="secondary" size="icon" className="lg:hidden" aria-label="Open menu">
              <Menu aria-hidden="true" />
            </Button>
          </SheetTrigger>
          <SheetContent side="right" className="p-6">
            <SheetTitle className="text-lg font-semibold">Menu</SheetTitle>
            <SheetDescription className="sr-only">Site navigation</SheetDescription>
            <nav aria-label="Mobile" className="flex flex-col gap-1">
              {[
                { label: "Capabilities", href: "#capabilities" },
                { label: "How it works", href: "#how-it-works" },
                { label: "API, MCP and A2A", href: "#own" },
                { label: "Pricing", href: "#pricing" },
              ].map((l) => (
                <SheetClose key={l.label} asChild>
                  <a href={l.href} className="flex h-11 items-center rounded-button px-3 text-[15px] font-medium hover:bg-surface-muted">
                    {l.label}
                  </a>
                </SheetClose>
              ))}
            </nav>
            <div className="mt-auto flex flex-col gap-3">
              <Button variant="secondary" asChild>
                <Link href="/sign-in">Log in</Link>
              </Button>
              <Button asChild>
                <Link href="/sign-up">
                  Get started <span aria-hidden="true">→</span>
                </Link>
              </Button>
            </div>
          </SheetContent>
        </Sheet>
      </div>
    </header>
  );
}
