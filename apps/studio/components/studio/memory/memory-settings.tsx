"use client";

import { useState } from "react";
import { toast } from "sonner";
import { errorMessage } from "@/lib/api";
import { DELETE_ALL_QUESTION, deleteAllMemories, exportHref, setMemorySettings, type MemorySettings } from "@/lib/memory";
import { Button } from "@/components/ui/button";
import { Switch } from "@/components/ui/switch";
import { ConfirmDialog } from "@/components/studio/confirm-dialog";

/** Memory on/off, sensitive topics, export and delete everything. */
export function MemorySettingsView({
  settings,
  onChanged,
  onDeleted,
}: {
  settings: MemorySettings;
  onChanged: (next: MemorySettings) => void;
  onDeleted: () => void;
}) {
  const [busy, setBusy] = useState(false);
  const [confirming, setConfirming] = useState(false);
  async function change(part: Partial<MemorySettings>) {
    setBusy(true);
    try {
      const next = await setMemorySettings(part);
      onChanged({ memory_enabled: next.memory_enabled, memory_sensitive: next.memory_sensitive });
    } catch (e) {
      toast(errorMessage(e));
    } finally {
      setBusy(false);
    }
  }
  return (
    <section aria-labelledby="mem-settings" className="flex flex-col gap-4">
      <h2 id="mem-settings" className="text-xl font-semibold text-text">
        Settings
      </h2>
      <div className="flex items-start gap-3">
        <Switch
          id="mem-on"
          checked={settings.memory_enabled}
          disabled={busy}
          onCheckedChange={(v) => void change({ memory_enabled: v })}
          aria-label="Memory"
          className="mt-1"
        />
        <label htmlFor="mem-on" className="flex flex-col text-[15px] text-text">
          <span className="font-medium">Memory</span>
          <span className="text-muted">
            {settings.memory_enabled ? "Agents use and save memories about you." : "Agents won't read or save memories."}
          </span>
        </label>
      </div>
      <div className="flex items-center gap-3">
        <Switch
          id="mem-sensitive"
          checked={settings.memory_sensitive}
          disabled={busy || !settings.memory_enabled}
          onCheckedChange={(v) => void change({ memory_sensitive: v })}
        />
        <label htmlFor="mem-sensitive" className="text-[15px] text-text">
          Include sensitive topics
        </label>
      </div>
      <div className="flex flex-wrap gap-2">
        <Button asChild variant="secondary">
          <a href={exportHref("json")} download>
            Export (JSON)
          </a>
        </Button>
        <Button asChild variant="secondary">
          <a href={exportHref("md")} download>
            Export (Markdown)
          </a>
        </Button>
        <Button variant="destructive" onClick={() => setConfirming(true)}>
          Delete everything
        </Button>
      </div>
      <ConfirmDialog
        open={confirming}
        onOpenChange={setConfirming}
        title="Delete everything"
        description={DELETE_ALL_QUESTION}
        confirmLabel="Delete everything"
        destructive
        onConfirm={async () => {
          try {
            await deleteAllMemories();
            onDeleted();
          } catch (e) {
            toast(errorMessage(e));
          }
        }}
      />
    </section>
  );
}
