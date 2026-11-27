"use client";

import { useEffect, useState } from "react";
import { Brain, ShieldCheck } from "lucide-react";
import { toast } from "sonner";
import {
  deleteMemory, getMemoryPolicy, listMemory, setMemoryPolicy, updateMemory, type MemoryEntry,
} from "@/lib/data";
import { useAgent } from "@/components/studio/agent-context";
import { EmptyState } from "@/components/studio/empty-state";
import { MemoryEntryRow } from "@/components/studio/memory-entry";
import { Select, SelectContent, SelectItem, SelectTrigger, SelectValue } from "@/components/ui/select";
import { Skeleton } from "@/components/ui/skeleton";

const SCOPES = ["Conversation only", "Per user", "Per agent", "Both"] as const;
const RETENTION = [
  { value: "7", label: "7 days" },
  { value: "30", label: "30 days" },
  { value: "90", label: "90 days" },
  { value: "0", label: "Forever" },
];

function scopeFromPolicy(text: string): (typeof SCOPES)[number] {
  const exact = SCOPES.find((x) => x === text);
  if (exact) return exact;
  const t = text.toLowerCase();
  if (t.includes("user") && t.includes("agent")) return "Both";
  if (t.includes("user")) return "Per user";
  if (t.includes("agent")) return "Per agent";
  return "Conversation only";
}

export default function Page() {
  const { id } = useAgent();
  const [entries, setEntries] = useState<MemoryEntry[] | null>(null);
  const [scope, setScope] = useState<string>("Conversation only");
  const [retention, setRetention] = useState("30");

  useEffect(() => {
    let live = true;
    Promise.all([listMemory(id), getMemoryPolicy(id)]).then(([e, p]) => {
      if (!live) return;
      setEntries(e);
      setScope(scopeFromPolicy(p.scope));
      setRetention(String(p.retentionDays));
    });
    return () => {
      live = false;
    };
  }, [id]);

  return (
    <div className="flex flex-col gap-8">
      <section aria-labelledby="mem-policy-h" className="rounded-card border border-border bg-surface p-5">
        <h2 id="mem-policy-h" className="text-xl font-semibold text-text">Memory policy</h2>
        <p className="mt-1 text-[15px] text-muted">Choose what the agent remembers and for how long.</p>
        <div className="mt-4 grid gap-4 sm:grid-cols-2">
          <div className="flex flex-col gap-1.5">
            <label id="mem-scope-l" className="text-[13px] font-medium text-text">Memory scope</label>
            <Select
              value={scope}
              onValueChange={(v) => {
                setScope(v);
                void setMemoryPolicy(id, { scope: v });
                toast("Memory scope updated");
              }}
            >
              <SelectTrigger aria-labelledby="mem-scope-l" className="w-full">
                <SelectValue />
              </SelectTrigger>
              <SelectContent>
                {SCOPES.map((s) => <SelectItem key={s} value={s}>{s}</SelectItem>)}
              </SelectContent>
            </Select>
          </div>
          <div className="flex flex-col gap-1.5">
            <label id="mem-ret-l" className="text-[13px] font-medium text-text">Retention</label>
            <Select
              value={retention}
              onValueChange={(v) => {
                setRetention(v);
                void setMemoryPolicy(id, { retentionDays: Number(v) });
                toast("Retention updated");
              }}
            >
              <SelectTrigger aria-labelledby="mem-ret-l" className="w-full">
                <SelectValue />
              </SelectTrigger>
              <SelectContent>
                {RETENTION.map((r) => <SelectItem key={r.value} value={r.value}>{r.label}</SelectItem>)}
              </SelectContent>
            </Select>
          </div>
        </div>
        <p className="mt-4 flex items-start gap-2 text-[13px] text-muted">
          <ShieldCheck className="mt-0.5 size-4 shrink-0" aria-hidden="true" />
          Memory can contain personal details people share in conversation. Keep retention as short as your use case allows,
          and delete any entry you do not want kept.
        </p>
      </section>

      <section aria-labelledby="mem-entries-h" className="flex flex-col gap-4">
        <h2 id="mem-entries-h" className="text-xl font-semibold text-text">Memory entries</h2>
        {!entries ? (
          <div aria-busy="true" className="flex flex-col gap-3">
            {[0, 1, 2].map((n) => <Skeleton key={n} className="h-[72px] rounded-card" />)}
          </div>
        ) : entries.length === 0 ? (
          <EmptyState
            icon={Brain}
            title="No memories yet"
            body="As the agent talks with people it saves useful details here. You can edit or delete anything it keeps."
          />
        ) : (
          <ul aria-label="Memory entries" className="divide-y divide-border rounded-card border border-border bg-surface">
            {entries.map((e) => (
              <MemoryEntryRow
                key={e.id}
                entry={e}
                onSave={async (eid, text) => {
                  await updateMemory(id, eid, text);
                  setEntries(await listMemory(id));
                }}
                onDelete={async (eid) => {
                  await deleteMemory(id, eid);
                  setEntries(await listMemory(id));
                  toast("Memory deleted");
                }}
              />
            ))}
          </ul>
        )}
      </section>
    </div>
  );
}
