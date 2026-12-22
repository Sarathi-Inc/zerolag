"use client";

import { useState } from "react";
import { errorMessage } from "@/lib/api";
import { deleteBase, type KnowledgeBase } from "@/lib/knowledge";
import { Button } from "@/components/ui/button";
import { Input } from "@/components/ui/input";
import { RadioGroup, RadioGroupItem } from "@/components/ui/radio-group";
import {
  Dialog,
  DialogContent,
  DialogDescription,
  DialogFooter,
  DialogHeader,
  DialogTitle,
} from "@/components/ui/dialog";
import { plural } from "./collections";

/** "A", "A and B", "A, B and C". */
const andList = (names: string[]) =>
  names.length <= 1 ? (names[0] ?? "") : `${names.slice(0, -1).join(", ")} and ${names[names.length - 1]}`;

/** The sentence that names the agents that lose a collection when it is deleted. */
export function deleteWarning(kb: Pick<KnowledgeBase, "name" | "connected_agents"> & Partial<Pick<KnowledgeBase, "read_by">>): string {
  const base = `This removes ${kb.name} and every document in it.`;
  const names = (kb.read_by ?? []).map((r) => r.name);
  if (names.length) {
    return `${base} ${andList(names)} ${names.length === 1 ? "reads" : "read"} it and will stop finding these documents.`;
  }
  if (kb.connected_agents === 0) return `${base} No agents are using it.`;
  return `${base} ${plural(kb.connected_agents, "agent")} ${kb.connected_agents === 1 ? "uses" : "use"} it and will stop finding these documents.`;
}

export function NameDialog({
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
  /** with `readers`, the chosen Who can read it value comes too */
  onSubmit: (name: string, reader: string) => Promise<void>;
  /** the Who can read it choices (a new collection); the first is the default */
  readers?: { value: string; label: string }[];
  busy: boolean;
  setBusy: (busy: boolean) => void;
  onClose?: () => void;
}

function NameForm({ title, description, initial, submitLabel, onSubmit, readers, busy, setBusy, onClose }: NameFormProps) {
  const [name, setName] = useState(initial);
  const [reader, setReader] = useState(readers?.[0]?.value ?? "personal");
  const [error, setError] = useState<string | null>(null);
  const trimmed = name.trim();

  async function submit(e: React.FormEvent) {
    e.preventDefault();
    if (!trimmed || busy) return;
    setBusy(true);
    setError(null);
    try {
      await onSubmit(trimmed, reader);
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
      {readers && readers.length > 1 ? (
        <div>
          <p id="kb-readers" className="mb-1.5 block text-[13px] font-medium text-text">
            Who can read it
          </p>
          <RadioGroup aria-labelledby="kb-readers" value={reader} onValueChange={setReader} disabled={busy} className="gap-2.5">
            {readers.map((o) => (
              <label key={o.value} className="flex cursor-pointer items-center gap-2.5 text-[14px] text-text">
                <RadioGroupItem value={o.value} />
                {o.label}
              </label>
            ))}
          </RadioGroup>
        </div>
      ) : null}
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
export function DeleteDialog({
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
          <DialogTitle className="text-xl font-semibold">{kb ? `Delete ${kb.name}?` : "Delete collection?"}</DialogTitle>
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

