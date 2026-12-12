"use client";

import { useEffect, useId, useRef, useState } from "react";
import { useRouter } from "next/navigation";
import {
  ArrowUpRight,
  BarChart3,
  Blocks,
  BookOpen,
  Bot,
  Brain,
  House,
  Search,
  Settings,
  ShieldCheck,
  Zap,
  type LucideIcon,
} from "lucide-react";
import { toast } from "sonner";
import { Dialog, DialogContent, DialogTitle } from "@/components/ui/dialog";
import { errorMessage } from "@/lib/api";
import { startThread, threadHref } from "@/lib/assistant";
import { listProjects } from "@/lib/data/agents";
import { startDraft } from "@/lib/data/creation";
import { employeeFor, listEmployees } from "@/lib/employees";
import { defaultIndex, paletteItems, type PaletteAgent, type PaletteItem } from "@/lib/palette";
import { cn } from "@/lib/utils";

const PAGE_ICONS: Record<string, LucideIcon> = {
  "/home": House,
  "/delegate": Zap,
  "/approvals": ShieldCheck,
  "/agents": Bot,
  "/knowledge": BookOpen,
  "/memory": Brain,
  "/connections": Blocks,
  "/usage": BarChart3,
  "/settings": Settings,
};

function iconFor(item: PaletteItem): LucideIcon {
  if (item.delegate !== undefined) return Zap;
  if (item.startAgent !== undefined) return ArrowUpRight;
  return (item.href && PAGE_ICONS[item.href]) || Bot;
}

/** The person's agents, by their AI employee's name when they have one. */
function usePaletteAgents(): PaletteAgent[] {
  const [agents, setAgents] = useState<PaletteAgent[]>([]);
  useEffect(() => {
    let live = true;
    Promise.all([listProjects(), listEmployees().catch(() => [])]).then(
      ([projects, employees]) =>
        live &&
        setAgents(
          projects.map((p) => ({
            id: p.id,
            name: employeeFor(employees, p.id)?.name || p.title || "Untitled agent",
            href: `/agents/${p.id}`,
          })),
        ),
      () => {},
    );
    return () => {
      live = false;
    };
  }, []);
  return agents;
}

function PaletteBody({ onClose }: { onClose: () => void }) {
  const router = useRouter();
  const agents = usePaletteAgents();
  const [query, setQuery] = useState("");
  const [picked, setPicked] = useState<number | null>(null);
  const listRef = useRef<HTMLUListElement>(null);
  const id = useId();
  const items = paletteItems(query, agents);
  const sel = Math.min(picked ?? defaultIndex(items), items.length - 1);
  const optionId = (i: number) => `${id}-opt-${i}`;

  useEffect(() => {
    listRef.current?.querySelector(`[aria-selected="true"]`)?.scrollIntoView({ block: "nearest" });
  }, [sel]);

  function go(item: PaletteItem | undefined) {
    if (!item) return;
    onClose();
    if (item.href) {
      router.push(item.href);
      return;
    }
    if (item.delegate !== undefined) {
      startThread(item.delegate).then(
        (r) => router.push(threadHref(r.thread_id)),
        (e) => toast(errorMessage(e, "Couldn't start that — try again.")),
      );
      return;
    }
    if (item.startAgent !== undefined) {
      startDraft(item.startAgent).then(
        (draftId) => router.push(`/agents/new/${draftId}`),
        (e) => toast(errorMessage(e, "Couldn't start that — try again.")),
      );
    }
  }

  function onKeyDown(e: React.KeyboardEvent<HTMLInputElement>) {
    if (e.key === "ArrowDown" || e.key === "ArrowUp") {
      e.preventDefault();
      if (!items.length) return;
      const step = e.key === "ArrowDown" ? 1 : -1;
      setPicked((sel + step + items.length) % items.length);
    } else if (e.key === "Enter") {
      e.preventDefault();
      go(items[sel]);
    }
  }

  return (
    <>
      <div className="flex items-center gap-3 border-b border-border px-[18px]">
        <Search className="size-[18px] shrink-0 text-ink-3" aria-hidden="true" />
        <label htmlFor={`${id}-q`} className="sr-only">
          Search agents and pages, or describe work
        </label>
        <input
          id={`${id}-q`}
          type="text"
          autoComplete="off"
          spellCheck={false}
          value={query}
          onChange={(e) => {
            setQuery(e.target.value);
            setPicked(null);
          }}
          onKeyDown={onKeyDown}
          placeholder="Search agents and pages, or describe work…"
          role="combobox"
          aria-expanded="true"
          aria-controls={`${id}-list`}
          aria-autocomplete="list"
          aria-activedescendant={items.length ? optionId(sel) : undefined}
          className="h-[58px] min-w-0 flex-1 bg-transparent text-[17px] text-text outline-none placeholder:text-ink-3"
        />
        <kbd aria-hidden="true" className="rounded-md bg-surface-muted px-1.5 py-1 font-mono text-[11px] leading-none text-ink-3">
          esc
        </kbd>
      </div>
      <ul
        ref={listRef}
        id={`${id}-list`}
        role="listbox"
        aria-label="Results"
        className="max-h-[min(380px,50vh)] overflow-y-auto p-2"
      >
        {items.map((item, i) => {
          const Icon = iconFor(item);
          return (
            <li
              key={`${item.hint}-${item.href ?? (item.delegate !== undefined ? "delegate" : "start")}-${item.label}`}
              id={optionId(i)}
              role="option"
              aria-selected={i === sel}
              onMouseMove={() => i !== sel && setPicked(i)}
              onClick={() => go(item)}
              className={cn(
                "flex cursor-pointer items-center gap-3 rounded-[12px] px-3 py-2.5 text-[14.5px] text-text",
                i === sel && "bg-surface-muted",
              )}
            >
              <span className="grid size-8 shrink-0 place-items-center rounded-[10px] bg-surface-muted text-muted">
                <Icon className="size-4" aria-hidden="true" />
              </span>
              <span className="min-w-0 flex-1 truncate">{item.label}</span>
              <small className="shrink-0 text-[12px] text-ink-3">{item.hint}</small>
            </li>
          );
        })}
      </ul>
      <div aria-hidden="true" className="flex gap-4 border-t border-border px-[18px] py-2.5 text-[12px] text-ink-3">
        <span>↑ ↓ to move</span>
        <span>↵ to open</span>
      </div>
    </>
  );
}

/** ⌘K: find any page or agent, or hand the typed words over to Delegate or as a new agent. */
export function CommandPalette({ open, onOpenChange }: { open: boolean; onOpenChange: (open: boolean) => void }) {
  // There is no DialogTrigger (the sidebar button, the mobile search button and ⌘K all open it),
  // so Radix has nothing to return focus to: remember what had focus and return it ourselves.
  const opener = useRef<HTMLElement | null>(null);
  return (
    <Dialog open={open} onOpenChange={onOpenChange}>
      <DialogContent
        showCloseButton={false}
        aria-describedby={undefined}
        onOpenAutoFocus={() => {
          // runs before focus moves into the dialog, so this is still the opener
          const el = document.activeElement;
          opener.current = el instanceof HTMLElement && el !== document.body ? el : null;
        }}
        onCloseAutoFocus={(e) => {
          e.preventDefault();
          if (opener.current?.isConnected) opener.current.focus();
          opener.current = null;
        }}
        className="top-[14vh] max-w-[min(620px,calc(100%-2rem))] translate-y-0 gap-0 overflow-hidden rounded-[22px] bg-surface p-0 shadow-[0_40px_100px_-30px_rgb(0_0_0/0.5)] sm:max-w-[620px]"
      >
        <DialogTitle className="sr-only">Search or hand over</DialogTitle>
        {open ? <PaletteBody onClose={() => onOpenChange(false)} /> : null}
      </DialogContent>
    </Dialog>
  );
}
