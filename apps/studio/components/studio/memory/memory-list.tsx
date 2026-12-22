"use client";

import { useState } from "react";
import { toast } from "sonner";
import { errorMessage } from "@/lib/api";
import {
  EMPTY_MEMORY,
  FILTERS,
  FULL_WARNING,
  KINDS,
  addMemory,
  countLine,
  filterMemories,
  kindLabel,
  showWarning,
  splitMemories,
  type SharedMemory,
  type MemoryFilter,
  type MemoryKind,
  type MemoryRow,
} from "@/lib/memory";
import { cn } from "@/lib/utils";
import { Button } from "@/components/ui/button";
import { Input } from "@/components/ui/input";
import { Select, SelectContent, SelectItem, SelectTrigger, SelectValue } from "@/components/ui/select";
import { SharedMemories } from "./shared-memories";
import { MemoryItem } from "./memory-item";
import { MemoryWaiting } from "./memory-waiting";

function AddMemory({ onAdded }: { onAdded: () => void }) {
  const [text, setText] = useState("");
  const [kind, setKind] = useState<MemoryKind>("fact");
  const [busy, setBusy] = useState(false);
  async function add() {
    const t = text.trim();
    if (!t) return;
    setBusy(true);
    try {
      await addMemory(t, kind);
      setText("");
      onAdded();
    } catch (e) {
      toast(errorMessage(e));
    } finally {
      setBusy(false);
    }
  }
  return (
    <form
      aria-label="Add a memory"
      className="flex flex-wrap items-center gap-2"
      onSubmit={(e) => {
        e.preventDefault();
        void add();
      }}
    >
      <Input aria-label="Add a memory" placeholder="Add a memory" value={text} maxLength={300} onChange={(e) => setText(e.target.value)} className="min-w-48 flex-1" />
      <Select value={kind} onValueChange={(v) => setKind(v as MemoryKind)}>
        <SelectTrigger aria-label="Kind" className="w-48">
          <SelectValue />
        </SelectTrigger>
        <SelectContent>
          {KINDS.map((k) => (
            <SelectItem key={k} value={k}>
              {kindLabel(k)}
            </SelectItem>
          ))}
        </SelectContent>
      </Select>
      <Button type="submit" disabled={busy || !text.trim()}>
        Add
      </Button>
    </form>
  );
}

/** The Memory page's main column: what's waiting, then what Zerolag remembers (filtered by group),
 *  then the closed facts in History, folded away. */
export function MemoryList({
  memories,
  count,
  shared = [],
  onChanged,
}: {
  memories: MemoryRow[];
  count: number;
  /** facts colleagues shared with the person */
  shared?: SharedMemory[];
  onChanged: () => void;
}) {
  const [filter, setFilter] = useState<MemoryFilter>("all");
  const { waiting, history } = splitMemories(memories);
  const shown = filterMemories(memories, filter);
  return (
    <div className="flex min-w-0 flex-col gap-10">
      <MemoryWaiting rows={waiting} onChanged={onChanged} />
      <section aria-labelledby="mem-active" className="flex flex-col gap-3">
        <div className="flex flex-wrap items-baseline justify-between gap-x-4 gap-y-1">
          <h2 id="mem-active" className="text-xl font-semibold text-text">
            What it remembers
          </h2>
          <span className="font-mono text-[12.5px] text-muted">
            <span className="sr-only">Memories kept: </span>
            {countLine(count)}
          </span>
        </div>
        {showWarning(count) ? (
          <p role="status" className="text-[13px] text-danger">
            {FULL_WARNING}
          </p>
        ) : null}
        <div role="group" aria-label="Show" className="flex flex-wrap gap-1.5">
          {FILTERS.map((f) => (
            <button
              key={f.value}
              type="button"
              aria-pressed={filter === f.value}
              onClick={() => setFilter(f.value)}
              className={cn(
                "h-8 rounded-full border border-border px-3 text-[13px] font-medium text-muted transition-colors hover:text-text focus-visible:ring-2 focus-visible:ring-primary focus-visible:outline-none",
                filter === f.value && "border-transparent bg-text text-background hover:text-background",
              )}
            >
              {f.label}
            </button>
          ))}
        </div>
        <AddMemory onAdded={onChanged} />
        {shown.length === 0 ? (
          <p className="rounded-card border border-border bg-surface px-5 py-6 text-[15px] text-muted">
            {filter === "all" ? EMPTY_MEMORY : "Nothing in this group yet."}
          </p>
        ) : (
          <ul aria-label="Memories" className="overflow-hidden rounded-card border border-border bg-surface">
            {shown.map((r) => (
              <MemoryItem key={r.id} memory={r} onChanged={onChanged} />
            ))}
          </ul>
        )}
        {history.length > 0 ? (
          <details className="group mt-2">
            <summary className="cursor-pointer text-[14px] font-medium text-muted hover:text-text">
              History <span className="font-normal">({history.length}, no longer used)</span>
            </summary>
            <ul aria-label="History" className="mt-3 overflow-hidden rounded-card border border-border bg-surface">
              {history.map((r) => (
                <MemoryItem key={r.id} memory={r} history onChanged={onChanged} />
              ))}
            </ul>
          </details>
        ) : null}
      </section>
      <SharedMemories rows={shared} />
    </div>
  );
}
