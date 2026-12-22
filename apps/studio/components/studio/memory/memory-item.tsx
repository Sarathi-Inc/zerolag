"use client";

import { useState } from "react";
import Link from "next/link";
import { Lock, Pencil, Pin, Share2, X } from "lucide-react";
import { toast } from "sonner";
import { errorMessage } from "@/lib/api";
import { threadHref } from "@/lib/assistant";
import { MEMORY_SHARE, SHARED_MARK, canShareMemory, day, deleteMemory, editMemory, kindLabel, pinMemory, shortDay, sourceLine, type MemoryRow } from "@/lib/memory";
import { Button } from "@/components/ui/button";
import { Input } from "@/components/ui/input";
import { ConfirmDialog } from "@/components/studio/confirm-dialog";
import { MemoryShareDialog } from "./memory-share-dialog";
import { cn } from "@/lib/utils";

const LOCKED_OWN = "Locked (you wrote it)";
const linkClass = "font-medium text-primary-ink underline-offset-2 hover:underline";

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
  const [sharing, setSharing] = useState(false);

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

  const canPin = m.pinned || !m.locked;
  return (
    <li className="flex items-start gap-3 border-b border-border px-4 py-3.5 last:border-b-0 sm:px-5">
      <div className="min-w-0 flex-1">
        {editing ? (
          <form
            className="flex flex-wrap items-center gap-2"
            onSubmit={(e) => {
              e.preventDefault();
              void save();
            }}
          >
            <Input
              aria-label="Memory text"
              value={draft}
              maxLength={300}
              autoFocus
              onChange={(e) => setDraft(e.target.value)}
              className="min-w-0 flex-1"
            />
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
          <p className="flex flex-wrap items-center gap-2 text-[15px] break-words whitespace-pre-wrap text-text">
            <span className="min-w-0">{m.text}</span>
            {m.basis === "inferred" ? (
              <span className="inline-flex h-5 items-center rounded-full bg-surface-muted px-2 text-[11.5px] font-medium text-text">
                Inferred
              </span>
            ) : null}
            {m.shared ? (
              <span className="inline-flex h-5 items-center rounded-full bg-primary-soft px-2 text-[11.5px] font-medium text-primary-ink">
                {SHARED_MARK}
              </span>
            ) : null}
            {m.locked && !m.pinned ? (
              <span className="inline-flex items-center text-muted" title={LOCKED_OWN}>
                <Lock className="size-3.5" aria-hidden="true" />
                <span className="sr-only">{LOCKED_OWN}</span>
              </span>
            ) : null}
          </p>
        )}
        <p className="mt-1 flex flex-wrap items-center gap-x-2.5 gap-y-0.5 text-xs text-muted">
          <span className="rounded-full bg-surface-muted px-2 py-px font-medium text-text">{kindLabel(m.kind)}</span>
          {history ? (
            <span>{`from ${day(m.valid_from)} to ${day(m.valid_to)}`}</span>
          ) : (
            <span>{sourceLine(m)}</span>
          )}
          {m.applies_to !== "always" ? <span>For {m.applies_label}</span> : null}
          {m.agent_id ? (
            // an AI employee's thread is its conversation, not a Delegate task
            <Link href={`/agents/${m.agent_id}`} className={linkClass}>
              Open the conversation
            </Link>
          ) : m.thread_id ? (
            <Link href={threadHref(m.thread_id)} className={linkClass}>
              Open the task
            </Link>
          ) : null}
          {m.last_used_at ? <span title={day(m.last_used_at)}>Used {shortDay(m.last_used_at)}</span> : null}
        </p>
      </div>
      {!history && !editing ? (
        <div className="flex shrink-0 items-center gap-0.5">
          {canPin ? (
            <Button
              size="icon"
              variant="tertiary"
              disabled={busy}
              aria-pressed={m.pinned}
              aria-label={m.pinned ? "Unpin" : "Pin, so it's always used"}
              title={m.pinned ? "Unpin" : "Pin, so it's always used"}
              className={cn("size-8 text-muted", m.pinned && "bg-primary-soft text-primary-ink")}
              onClick={() => void run(() => pinMemory(m.id, !m.pinned))}
            >
              <Pin />
            </Button>
          ) : null}
          {canShareMemory(m) || m.shared ? (
            <Button
              size="icon"
              variant="tertiary"
              disabled={busy}
              aria-label={MEMORY_SHARE}
              title={MEMORY_SHARE}
              className={cn("size-8 text-muted", m.shared && "bg-primary-soft text-primary-ink")}
              onClick={() => setSharing(true)}
            >
              <Share2 />
            </Button>
          ) : null}
          <Button
            size="icon"
            variant="tertiary"
            disabled={busy}
            aria-label="Edit"
            title="Edit"
            className="size-8 text-muted"
            onClick={() => {
              setDraft(m.text);
              setEditing(true);
            }}
          >
            <Pencil />
          </Button>
          <Button
            size="icon"
            variant="tertiary"
            disabled={busy}
            aria-label="Delete"
            title="Delete"
            className="size-8 text-muted"
            onClick={() => setConfirming(true)}
          >
            <X />
          </Button>
        </div>
      ) : null}
      {sharing ? <MemoryShareDialog id={m.id} open={sharing} onOpenChange={setSharing} onChanged={onChanged} /> : null}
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
