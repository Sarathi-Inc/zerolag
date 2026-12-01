"use client";

import { useEffect, useState } from "react";
import Link from "next/link";
import { BookOpen, CloudOff, MoreHorizontal, Pencil, Plus, Trash2 } from "lucide-react";
import { errorMessage } from "@/lib/api";
import { createBase, deleteBase, listBases, updateBase, type KnowledgeBase } from "@/lib/knowledge";
import { PageHeader } from "@/components/studio/page-header";
import { EmptyState } from "@/components/studio/empty-state";
import { relativeTime } from "@/components/studio/agent-row";
import { Button } from "@/components/ui/button";
import { Input } from "@/components/ui/input";
import { Skeleton } from "@/components/ui/skeleton";
import {
  Dialog,
  DialogContent,
  DialogDescription,
  DialogFooter,
  DialogHeader,
  DialogTitle,
} from "@/components/ui/dialog";
import { DropdownMenu, DropdownMenuContent, DropdownMenuItem, DropdownMenuTrigger } from "@/components/ui/dropdown-menu";

const plural = (n: number, one: string, many = `${one}s`) => `${n} ${n === 1 ? one : many}`;

/** The sentence that names how many agents lose a knowledge base when it is deleted. */
export function deleteWarning(kb: Pick<KnowledgeBase, "name" | "connected_agents">): string {
  const base = `This removes ${kb.name} and every document in it.`;
  if (kb.connected_agents === 0) return `${base} No agents are using it.`;
  return `${base} ${plural(kb.connected_agents, "agent")} ${kb.connected_agents === 1 ? "uses" : "use"} it and will stop finding these documents.`;
}

function NameDialog({
  open,
  onOpenChange,
  ...form
}: {
  open: boolean;
  onOpenChange: (open: boolean) => void;
} & Omit<NameFormProps, "setBusy" | "busy">) {
  const [busy, setBusy] = useState(false);
  return (
    <Dialog open={open} onOpenChange={(o) => !busy && onOpenChange(o)}>
      {/* The dialog's content unmounts when closed, so each opening starts from `initial`. */}
      <DialogContent className="sm:max-w-md">
        <NameForm {...form} busy={busy} setBusy={setBusy} onClose={() => onOpenChange(false)} />
      </DialogContent>
    </Dialog>
  );
}

interface NameFormProps {
  title: string;
  description: string;
  initial: string;
  submitLabel: string;
  onSubmit: (name: string) => Promise<void>;
  busy: boolean;
  setBusy: (busy: boolean) => void;
  onClose?: () => void;
}

function NameForm({ title, description, initial, submitLabel, onSubmit, busy, setBusy, onClose }: NameFormProps) {
  const [name, setName] = useState(initial);
  const [error, setError] = useState<string | null>(null);
  const trimmed = name.trim();

  async function submit(e: React.FormEvent) {
    e.preventDefault();
    if (!trimmed || busy) return;
    setBusy(true);
    setError(null);
    try {
      await onSubmit(trimmed);
      onClose?.();
    } catch (err) {
      setError(errorMessage(err));
    } finally {
      setBusy(false);
    }
  }

  return (
    <form onSubmit={submit} className="grid gap-4">
      <DialogHeader>
        <DialogTitle className="text-xl font-semibold">{title}</DialogTitle>
        <DialogDescription>{description}</DialogDescription>
      </DialogHeader>
      <div>
        <label htmlFor="kb-name" className="mb-1.5 block text-[13px] font-medium text-text">
          Name
        </label>
        <Input
          id="kb-name"
          value={name}
          maxLength={120}
          autoComplete="off"
          placeholder="For example, Company policies"
          aria-invalid={error ? true : undefined}
          aria-describedby={error ? "kb-name-error" : undefined}
          onChange={(e) => setName(e.target.value)}
        />
        {error ? (
          <p id="kb-name-error" role="alert" className="mt-1.5 text-[13px] text-danger">
            {error}
          </p>
        ) : null}
      </div>
      <DialogFooter>
        <Button type="button" variant="secondary" disabled={busy} onClick={onClose}>
          Cancel
        </Button>
        <Button type="submit" disabled={busy || !trimmed}>
          {submitLabel}
        </Button>
      </DialogFooter>
    </form>
  );
}

/** Stays open on failure and shows the API's sentence; closes only once the base is gone. */
function DeleteDialog({
  kb,
  onClose,
  onDeleted,
}: {
  kb: KnowledgeBase | null;
  onClose: () => void;
  onDeleted: (id: string) => void;
}) {
  const [busy, setBusy] = useState(false);
  const [error, setError] = useState<string | null>(null);
  return (
    <Dialog
      open={kb !== null}
      onOpenChange={(o) => {
        if (o || busy) return;
        setError(null);
        onClose();
      }}
    >
      <DialogContent role="alertdialog" className="sm:max-w-md">
        <DialogHeader>
          <DialogTitle className="text-xl font-semibold">{kb ? `Delete ${kb.name}?` : "Delete knowledge base?"}</DialogTitle>
          <DialogDescription>{kb ? deleteWarning(kb) : ""}</DialogDescription>
        </DialogHeader>
        {error ? (
          <p role="alert" className="text-[13px] text-danger">
            {error}
          </p>
        ) : null}
        <DialogFooter>
          <Button
            variant="secondary"
            disabled={busy}
            onClick={() => {
              setError(null);
              onClose();
            }}
          >
            Cancel
          </Button>
          <Button
            variant="destructive"
            disabled={busy}
            onClick={async () => {
              if (!kb || busy) return;
              setBusy(true);
              setError(null);
              try {
                await deleteBase(kb.id);
                onDeleted(kb.id);
                onClose();
              } catch (err) {
                setError(errorMessage(err));
              } finally {
                setBusy(false);
              }
            }}
          >
            Delete
          </Button>
        </DialogFooter>
      </DialogContent>
    </Dialog>
  );
}

function KbRow({
  kb,
  onRename,
  onDelete,
}: {
  kb: KnowledgeBase;
  onRename: () => void;
  onDelete: () => void;
}) {
  const parts = [
    plural(kb.document_count, "document"),
    `${kb.indexed_count} indexed`,
    ...(kb.queued_count > 0 ? [`${kb.queued_count} queued`] : []),
  ];
  return (
    <li className="flex items-center gap-2 rounded-card border border-border bg-surface transition-colors duration-150 hover:bg-surface-muted has-[a:focus-visible]:ring-2 has-[a:focus-visible]:ring-primary">
      <Link
        href={`/knowledge/${kb.id}`}
        className="flex min-w-0 flex-1 items-center gap-3 rounded-card py-3 pl-4 focus-visible:outline-none"
      >
        <span className="flex size-9 shrink-0 items-center justify-center rounded-input bg-primary-soft text-primary">
          <BookOpen className="size-[18px]" aria-hidden="true" />
        </span>
        <span className="min-w-0 flex-1">
          <span className="block truncate text-[15px] font-medium text-text">{kb.name}</span>
          <span className="block truncate text-[13px] text-muted">
            {parts.join(" · ")}
            <span className="sm:hidden">
              {kb.updated_at ? ` · Updated ${relativeTime(kb.updated_at)}` : ""}
            </span>
          </span>
        </span>
        <span className="hidden w-32 shrink-0 text-right text-[13px] text-muted sm:block">
          {kb.updated_at ? `Updated ${relativeTime(kb.updated_at)}` : "No documents yet"}
        </span>
      </Link>
      <DropdownMenu>
        <DropdownMenuTrigger asChild>
          <Button variant="tertiary" size="icon" aria-label={`Actions for ${kb.name}`} className="mr-2 size-8 text-muted">
            <MoreHorizontal />
          </Button>
        </DropdownMenuTrigger>
        <DropdownMenuContent align="end">
          <DropdownMenuItem onSelect={onRename}>
            <Pencil aria-hidden="true" /> Rename
          </DropdownMenuItem>
          <DropdownMenuItem variant="destructive" onSelect={onDelete}>
            <Trash2 aria-hidden="true" /> Delete
          </DropdownMenuItem>
        </DropdownMenuContent>
      </DropdownMenu>
    </li>
  );
}

export function KbList() {
  const [bases, setBases] = useState<KnowledgeBase[] | null>(null);
  const [failed, setFailed] = useState(false);
  const [attempt, setAttempt] = useState(0);
  const [creating, setCreating] = useState(false);
  const [renaming, setRenaming] = useState<KnowledgeBase | null>(null);
  const [deleting, setDeleting] = useState<KnowledgeBase | null>(null);

  useEffect(() => {
    let live = true;
    listBases().then(
      (b) => live && setBases(b),
      () => live && setFailed(true),
    );
    return () => {
      live = false;
    };
  }, [attempt]);

  const newButton = (
    <Button onClick={() => setCreating(true)}>
      <Plus aria-hidden="true" /> New knowledge base
    </Button>
  );

  return (
    <div className="mx-auto w-full max-w-[1100px] pt-6 md:pt-8">
      <PageHeader
        title="Knowledge"
        description="Documents your whole company shares. Connect them to any agent."
        actions={bases && bases.length > 0 ? newButton : undefined}
      />
      <p className="mt-2 text-[13px] text-muted">
        How Zerolag understands your documents →{" "}
        <Link href="/knowledge/ontology" className="font-medium text-primary hover:underline">
          Ontology
        </Link>
      </p>
      <div className="mt-6">
        {failed ? (
          <EmptyState
            icon={CloudOff}
            title="Can't load your knowledge"
            body="Check your connection and try again."
            action={
              <Button
                onClick={() => {
                  setFailed(false);
                  setAttempt((n) => n + 1);
                }}
              >
                Retry
              </Button>
            }
          />
        ) : !bases ? (
          <Skeleton className="h-40 rounded-card" />
        ) : bases.length === 0 ? (
          <EmptyState
            icon={BookOpen}
            title="No knowledge yet"
            body="Add your company's documents once and let any agent use them."
            action={newButton}
          />
        ) : (
          <ul aria-label="Knowledge bases" className="flex flex-col gap-2">
            {bases.map((kb) => (
              <KbRow key={kb.id} kb={kb} onRename={() => setRenaming(kb)} onDelete={() => setDeleting(kb)} />
            ))}
          </ul>
        )}
      </div>

      <NameDialog
        open={creating}
        onOpenChange={setCreating}
        title="New knowledge base"
        description="Give it a name people will recognise. You can add documents next."
        initial=""
        submitLabel="Create"
        onSubmit={async (name) => {
          const kb = await createBase(name);
          setBases((prev) => [...(prev ?? []), kb].sort((a, b) => a.name.localeCompare(b.name)));
        }}
      />
      <NameDialog
        open={renaming !== null}
        onOpenChange={(o) => !o && setRenaming(null)}
        title="Rename knowledge base"
        description="Agents keep using it under the new name."
        initial={renaming?.name ?? ""}
        submitLabel="Save"
        onSubmit={async (name) => {
          if (!renaming) return;
          const updated = await updateBase(renaming.id, { name });
          setBases((prev) =>
            (prev ?? [])
              .map((b) => (b.id === updated.id ? { ...b, name: updated.name } : b))
              .sort((a, b) => a.name.localeCompare(b.name)),
          );
        }}
      />
      <DeleteDialog
        kb={deleting}
        onClose={() => setDeleting(null)}
        onDeleted={(id) => setBases((prev) => (prev ?? []).filter((b) => b.id !== id))}
      />
    </div>
  );
}
