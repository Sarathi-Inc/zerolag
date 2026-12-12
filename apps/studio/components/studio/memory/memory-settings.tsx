"use client";

import { useState, type ReactNode } from "react";
import Link from "next/link";
import { toast } from "sonner";
import { errorMessage } from "@/lib/api";
import { DELETE_ALL_QUESTION, deleteAllMemories, exportHref, setMemorySettings, type MemorySettings } from "@/lib/memory";
import { Button } from "@/components/ui/button";
import { Switch } from "@/components/ui/switch";
import { ConfirmDialog } from "@/components/studio/confirm-dialog";

const linkClass = "font-semibold text-text underline underline-offset-[3px] hover:text-primary-ink";

function Card({ id, title, children }: { id: string; title: string; children: ReactNode }) {
  return (
    <section aria-labelledby={id} className="flex min-w-0 flex-col gap-3 rounded-card border border-border bg-surface p-5">
      <h2 id={id} className="text-[17px] font-semibold text-text">
        {title}
      </h2>
      {children}
    </section>
  );
}

function SwitchRow({
  id,
  label,
  note,
  checked,
  disabled,
  onChange,
}: {
  id: string;
  label: string;
  note: string;
  checked: boolean;
  disabled: boolean;
  onChange: (on: boolean) => void;
}) {
  return (
    <div className="grid grid-cols-[minmax(0,1fr)_auto] items-center gap-3.5">
      <label htmlFor={id} className="flex flex-col">
        <span className="text-[14px] font-semibold text-text">{label}</span>
        <span id={`${id}-note`} className="mt-0.5 text-[12.5px] leading-snug text-muted">
          {note}
        </span>
      </label>
      <Switch id={id} checked={checked} disabled={disabled} aria-describedby={`${id}-note`} onCheckedChange={onChange} />
    </div>
  );
}

/** The Memory page's side column: on/off, sensitive topics, your data, and what is kept elsewhere. */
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
    <>
      <Card id="mem-settings" title="Memory">
        <SwitchRow
          id="mem-on"
          label="Remember things about me"
          note={
            settings.memory_enabled
              ? "Agents use and save memories about you."
              : "Off: agents won't read or save memories."
          }
          checked={settings.memory_enabled}
          disabled={busy}
          onChange={(v) => void change({ memory_enabled: v })}
        />
      </Card>
      <Card id="mem-sensitive-h" title="Sensitive topics">
        <SwitchRow
          id="mem-sensitive"
          label="Include sensitive topics"
          note="Off means facts about health, beliefs, politics, sexuality and similar personal matters are never saved."
          checked={settings.memory_sensitive}
          disabled={busy || !settings.memory_enabled}
          onChange={(v) => void change({ memory_sensitive: v })}
        />
      </Card>
      <Card id="mem-data" title="Your data">
        <div className="flex flex-wrap gap-2">
          <Button asChild variant="secondary" size="sm">
            <a href={exportHref("json")} download>
              Export (JSON)
            </a>
          </Button>
          <Button asChild variant="secondary" size="sm">
            <a href={exportHref("md")} download>
              Export (Markdown)
            </a>
          </Button>
          <Button variant="destructive" size="sm" onClick={() => setConfirming(true)}>
            Delete everything
          </Button>
        </div>
      </Card>
      <Card id="mem-elsewhere" title="Kept somewhere else">
        <ul className="flex list-disc flex-col gap-1.5 pl-5 text-[14px] text-muted">
          <li>
            Company documents are in{" "}
            <Link href="/knowledge" className={linkClass}>
              Knowledge
            </Link>
            .
          </li>
          <li>Corrections to an AI employee become saved tests in its Learning tab.</li>
          <li>A deployed chat agent remembering its own users is a setting in its Setup tab.</li>
        </ul>
      </Card>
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
    </>
  );
}
