"use client";

import { useState } from "react";
import { useRouter } from "next/navigation";
import { errorMessage } from "@/lib/api";
import { saveSkill } from "@/lib/skills";
import { Button } from "@/components/ui/button";
import { Input } from "@/components/ui/input";
import { Textarea } from "@/components/ui/textarea";
import { Dialog, DialogContent, DialogDescription, DialogFooter, DialogHeader, DialogTitle } from "@/components/ui/dialog";

export const NAME_HINT = "Lowercase letters, numbers and dashes, like lead-follow-up.";

function Form({ onClose }: { onClose: () => void }) {
  const router = useRouter();
  const [name, setName] = useState("");
  const [description, setDescription] = useState("");
  const [body, setBody] = useState("");
  const [busy, setBusy] = useState(false);
  const [error, setError] = useState<string | null>(null);
  const ready = name.trim() && description.trim() && body.trim();

  async function submit(e: React.FormEvent) {
    e.preventDefault();
    if (!ready || busy) return;
    setBusy(true);
    setError(null);
    try {
      const made = await saveSkill(name.trim(), { description: description.trim(), body, files: {} }, true);
      onClose();
      router.push(`/skills/${encodeURIComponent(made.name)}`);
    } catch (err) {
      setError(errorMessage(err));
      setBusy(false);
    }
  }

  return (
    <form onSubmit={submit} className="grid gap-4">
      <DialogHeader>
        <DialogTitle className="text-xl font-semibold">New skill</DialogTitle>
        <DialogDescription>Write down what to do and when. You can add reference files next.</DialogDescription>
      </DialogHeader>
      <div>
        <label htmlFor="skill-name" className="mb-1.5 block text-[13px] font-medium text-text">
          Name
        </label>
        <Input id="skill-name" value={name} maxLength={64} autoComplete="off" placeholder="lead-follow-up" onChange={(e) => setName(e.target.value)} />
        <p className="mt-1 text-[12px] text-muted">{NAME_HINT}</p>
      </div>
      <div>
        <label htmlFor="skill-desc" className="mb-1.5 block text-[13px] font-medium text-text">
          What it&apos;s for and when to use it
        </label>
        <Input id="skill-desc" value={description} maxLength={300} autoComplete="off" onChange={(e) => setDescription(e.target.value)} />
      </div>
      <div>
        <label htmlFor="skill-body" className="mb-1.5 block text-[13px] font-medium text-text">
          Steps
        </label>
        <Textarea id="skill-body" value={body} rows={8} onChange={(e) => setBody(e.target.value)} />
      </div>
      {error ? (
        <p role="alert" className="text-[13px] text-danger">
          {error}
        </p>
      ) : null}
      <DialogFooter>
        <Button type="button" variant="secondary" disabled={busy} onClick={onClose}>
          Cancel
        </Button>
        <Button type="submit" disabled={busy || !ready}>
          Create
        </Button>
      </DialogFooter>
    </form>
  );
}

export function NewSkillDialog({ open, onOpenChange }: { open: boolean; onOpenChange: (open: boolean) => void }) {
  return (
    <Dialog open={open} onOpenChange={onOpenChange}>
      {/* the content unmounts when closed, so each opening starts empty */}
      <DialogContent className="sm:max-w-lg">
        <Form onClose={() => onOpenChange(false)} />
      </DialogContent>
    </Dialog>
  );
}
