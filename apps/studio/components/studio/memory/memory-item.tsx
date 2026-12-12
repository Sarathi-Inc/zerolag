"use client";

import { useState } from "react";
import Link from "next/link";
import { Lock, Pin } from "lucide-react";
import { toast } from "sonner";
import { errorMessage } from "@/lib/api";
import { threadHref } from "@/lib/assistant";
import { appliesLabel, day, deleteMemory, editMemory, pinMemory, type MemoryRow } from "@/lib/memory";
import { Button } from "@/components/ui/button";
import { Input } from "@/components/ui/input";
import { ConfirmDialog } from "@/components/studio/confirm-dialog";

const LOCKED_OWN = "Locked (you wrote it)";

/** One remembered fact, or (read-only) one closed fact in History. */
export function MemoryItem({
  memory: m,
  history = false,
  onChanged,
}: {
  memory: MemoryRow;
  history?: boolean;
  onChanged: () => void;
}) {
  const [editing, setEditing] = useState(false);
  const [draft, setDraft] = useState(m.text);
  const [busy, setBusy] = useState(false);
  const [confirming, setConfirming] = useState(false);

  async function run(action: () => Promise<unknown>) {
    setBusy(true);
    try {
      await action();
      onChanged();
      return true;
    } catch (e) {
      toast(errorMessage(e));
      return false;
    } finally {
      setBusy(false);
    }
  }
  async function save() {
    const text = draft.trim();
    if (!text) return;
    if (text === m.text || (await run(() => editMemory(m.id, text)))) setEditing(false);
  }

  return (
    <li className="flex flex-col gap-2 rounded-input border border-border bg-surface p-3">
      {editing ? (
        <form
          className="flex flex-wrap items-center gap-2"
          onSubmit={(e) => {
            e.preventDefault();
            void save();
          }}
        >
          <Input aria-label="Memory text" value={draft} maxLength={300} onChange={(e) => setDraft(e.target.value)} className="min-w-0 flex-1" />
          <Button type="submit" size="sm" disabled={busy || !draft.trim()}>
            Save
          </Button>
          <Button
            type="button"
            size="sm"
            variant="tertiary"
            onClick={() => {
              setDraft(m.text);
              setEditing(false);
            }}
          >
            Cancel
          </Button>
        </form>
      ) : (
        <div className="flex flex-wrap items-center gap-2">
          <p className="min-w-0 text-[15px] break-words whitespace-pre-wrap text-text">{m.text}</p>
          {m.basis === "inferred" ? (
            <span className="inline-flex h-6 items-center rounded-full bg-surface-muted px-2.5 text-xs font-medium text-text">Inferred</span>
          ) : null}
          {m.locked ? (
            <span className="inline-flex items-center text-muted" title={m.pinned ? "Pinned" : LOCKED_OWN}>
              <Lock className="size-3.5" aria-hidden="true" />
              <span className="sr-only">{m.pinned ? "Pinned" : LOCKED_OWN}</span>
            </span>
          ) : null}
        </div>
      )}
      <p className="flex flex-wrap items-center gap-x-3 gap-y-0.5 text-xs text-muted">
        {history ? <span>{`from ${day(m.valid_from)} to ${day(m.valid_to)}`}</span> : <span>{appliesLabel(m)}</span>}
        {m.agent && m.agent !== "You" ? <span>Learned by {m.agent}</span> : null}
        {m.agent_id ? (
          // an AI employee's thread is its conversation, not a Delegate task
          <Link href={`/agents/${m.agent_id}`} className="font-medium text-primary-ink hover:underline">
            Open the conversation
          </Link>
        ) : m.thread_id ? (
          <Link href={threadHref(m.thread_id)} className="font-medium text-primary-ink hover:underline">
            Open the task
          </Link>
        ) : null}
        {m.last_used_at ? <span>Used {day(m.last_used_at)}</span> : null}
      </p>
      {!history && !editing ? (
        <div className="flex flex-wrap gap-1">
          <Button size="sm" variant="tertiary" disabled={busy} onClick={() => setEditing(true)}>
            Edit
          </Button>
          {m.pinned || !m.locked ? (
            <Button size="sm" variant="tertiary" disabled={busy} aria-pressed={m.pinned} onClick={() => void run(() => pinMemory(m.id, !m.pinned))}>
              <Pin aria-hidden="true" /> {m.pinned ? "Unpin" : "Pin"}
            </Button>
          ) : null}
          <Button size="sm" variant="tertiary" disabled={busy} onClick={() => setConfirming(true)}>
            Delete
          </Button>
        </div>
      ) : null}
      <ConfirmDialog
        open={confirming}
        onOpenChange={setConfirming}
        title="Delete this memory?"
        description="Agents will no longer know this."
        confirmLabel="Delete"
        destructive
        onConfirm={async () => {
          await run(() => deleteMemory(m.id));
        }}
      />
    </li>
  );
}
