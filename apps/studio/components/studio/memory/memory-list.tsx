"use client";

import { useState } from "react";
import { toast } from "sonner";
import { errorMessage } from "@/lib/api";
import {
  EMPTY_MEMORY,
  FULL_WARNING,
  KINDS,
  addMemory,
  kindLabel,
  kindName,
  showWarning,
  splitMemories,
  type MemoryKind,
  type MemoryRow,
} from "@/lib/memory";
import { Button } from "@/components/ui/button";
import { Input } from "@/components/ui/input";
import { Select, SelectContent, SelectItem, SelectTrigger, SelectValue } from "@/components/ui/select";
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
        <SelectTrigger aria-label="Kind" className="w-36">
          <SelectValue />
        </SelectTrigger>
        <SelectContent>
          {KINDS.map((k) => (
            <SelectItem key={k} value={k}>
              {kindName(k)}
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

/** The Memory page's body: count and warning, what's waiting, what Zerolag remembers by kind, history. */
export function MemoryList({
  memories,
  count,
  onChanged,
}: {
  memories: MemoryRow[];
  count: number;
  onChanged: () => void;
}) {
  const { waiting, active, history } = splitMemories(memories);
  return (
    <div className="flex flex-col gap-8">
      <div className="flex flex-col gap-1">
        <p className="text-[15px] text-text">{count === 1 ? "1 memory" : `${count} memories`}</p>
        {showWarning(count) ? (
          <p role="status" className="text-[13px] text-danger">
            {FULL_WARNING}
          </p>
        ) : null}
      </div>
      <AddMemory onAdded={onChanged} />
      <MemoryWaiting rows={waiting} onChanged={onChanged} />
      <section aria-labelledby="mem-active" className="flex flex-col gap-4">
        <h2 id="mem-active" className="text-xl font-semibold text-text">
          What Zerolag remembers
        </h2>
        {active.length === 0 ? <p className="text-[15px] text-muted">{EMPTY_MEMORY}</p> : null}
        {active.map((g) => (
          <div key={g.kind} className="flex flex-col gap-2">
            <h3 className="text-[15px] font-semibold text-text">{kindLabel(g.kind)}</h3>
            <ul className="flex flex-col gap-2">
              {g.rows.map((r) => (
                <MemoryItem key={r.id} memory={r} onChanged={onChanged} />
              ))}
            </ul>
          </div>
        ))}
      </section>
      {history.length > 0 ? (
        <section aria-labelledby="mem-history" className="flex flex-col gap-3">
          <h2 id="mem-history" className="text-xl font-semibold text-text">
            History
          </h2>
          <ul className="flex flex-col gap-2">
            {history.map((r) => (
              <MemoryItem key={r.id} memory={r} history onChanged={onChanged} />
            ))}
          </ul>
        </section>
      ) : null}
    </div>
  );
}
