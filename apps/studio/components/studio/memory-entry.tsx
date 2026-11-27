"use client";

import { useState } from "react";
import { Pencil, Trash2, User, Bot } from "lucide-react";
import type { MemoryEntry as Entry } from "@/lib/data";
import { relativeTime } from "@/components/studio/agent-row";
import { ConfirmDialog } from "@/components/studio/confirm-dialog";
import { Button } from "@/components/ui/button";
import { Textarea } from "@/components/ui/textarea";

export function MemoryEntryRow({
  entry,
  onSave,
  onDelete,
}: {
  entry: Entry;
  onSave: (id: string, text: string) => void | Promise<void>;
  onDelete: (id: string) => void | Promise<void>;
}) {
  const [editing, setEditing] = useState(false);
  const [draft, setDraft] = useState(entry.text);
  const [confirming, setConfirming] = useState(false);
  const Icon = entry.scope === "user" ? User : Bot;

  return (
    <li className="flex flex-wrap items-start gap-x-3 gap-y-3 p-4">
      <span className="flex size-10 shrink-0 items-center justify-center rounded-input bg-primary-soft text-primary">
        <Icon className="size-5" aria-hidden="true" />
      </span>
      <div className="min-w-0 flex-1 basis-48">
        {editing ? (
          <div className="flex flex-col gap-2">
            <Textarea aria-label="Memory text" value={draft} onChange={(e) => setDraft(e.target.value)} rows={2} />
            <div className="flex gap-2">
              <Button
                size="sm"
                disabled={draft.trim() === ""}
                onClick={() => {
                  onSave(entry.id, draft.trim());
                  setEditing(false);
                }}
              >
                Save
              </Button>
              <Button
                size="sm"
                variant="secondary"
                onClick={() => {
                  setDraft(entry.text);
                  setEditing(false);
                }}
              >
                Cancel
              </Button>
            </div>
          </div>
        ) : (
          <p className="text-[15px] text-text">{entry.text}</p>
        )}
        <p className="mt-0.5 text-[13px] text-muted">
          {entry.scope === "user" ? "User memory" : "Agent memory"} ·{" "}
          {entry.kind === "persistent" ? "Persistent" : "This conversation"} · Created {relativeTime(entry.createdAt)}
        </p>
      </div>
      {editing ? null : (
        <div className="flex items-center gap-1">
          <Button variant="tertiary" size="icon" aria-label={`Edit memory: ${entry.text}`} onClick={() => setEditing(true)}>
            <Pencil aria-hidden="true" />
          </Button>
          <Button variant="tertiary" size="icon" aria-label={`Delete memory: ${entry.text}`} onClick={() => setConfirming(true)}>
            <Trash2 aria-hidden="true" />
          </Button>
        </div>
      )}
      <ConfirmDialog
        open={confirming}
        onOpenChange={setConfirming}
        title="Delete this memory?"
        description="The agent will no longer remember this. This cannot be undone."
        confirmLabel="Delete memory"
        destructive
        onConfirm={() => onDelete(entry.id)}
      />
    </li>
  );
}
