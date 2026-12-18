"use client";

import { useState } from "react";
import { useRouter } from "next/navigation";
import { errorMessage } from "@/lib/api";
import { importSkill, previewImport, type SkillPreview } from "@/lib/skills";
import { Button } from "@/components/ui/button";
import { Input } from "@/components/ui/input";
import { Dialog, DialogContent, DialogDescription, DialogFooter, DialogHeader, DialogTitle } from "@/components/ui/dialog";

export const EXISTS_NOTE = "You already have a skill with this name. If it came from this link, importing adds a new version.";

/** What importing would add, in a sentence. */
export function previewLine(p: Pick<SkillPreview, "files" | "license">): string {
  const n = Object.keys(p.files).length;
  const files = n === 0 ? "no extra files" : `${n} ${n === 1 ? "file" : "files"}`;
  return `${files}${p.license ? `, ${p.license} licence` : ""}`;
}

function Form({ onClose }: { onClose: () => void }) {
  const router = useRouter();
  const [url, setUrl] = useState("");
  const [preview, setPreview] = useState<SkillPreview | null>(null);
  const [busy, setBusy] = useState(false);
  const [error, setError] = useState<string | null>(null);

  async function look(e: React.FormEvent) {
    e.preventDefault();
    if (!url.trim() || busy) return;
    setBusy(true);
    setError(null);
    try {
      setPreview(await previewImport(url.trim()));
    } catch (err) {
      setPreview(null);
      setError(errorMessage(err));
    } finally {
      setBusy(false);
    }
  }

  async function add() {
    if (!preview || busy) return;
    setBusy(true);
    setError(null);
    try {
      const made = await importSkill(url.trim());
      onClose();
      router.push(`/skills/${encodeURIComponent(made.name)}`);
    } catch (err) {
      setError(errorMessage(err));
      setBusy(false);
    }
  }

  return (
    <form onSubmit={look} className="grid gap-4">
      <DialogHeader>
        <DialogTitle className="text-xl font-semibold">Import from link</DialogTitle>
        <DialogDescription>
          Paste a link to a skill folder on GitHub. Zerolag reads its text and files; nothing in it is run.
        </DialogDescription>
      </DialogHeader>
      <div>
        <label htmlFor="skill-url" className="mb-1.5 block text-[13px] font-medium text-text">
          Link
        </label>
        <Input
          id="skill-url"
          value={url}
          autoComplete="off"
          placeholder="https://github.com/owner/repo/tree/main/skills/name"
          onChange={(e) => {
            setUrl(e.target.value);
            setPreview(null);
          }}
        />
      </div>
      {preview ? (
        <div className="rounded-input border border-border bg-surface-muted p-3 text-[14px]">
          <p className="font-medium text-text">{preview.name}</p>
          <p className="text-muted">{preview.description}</p>
          <p className="mt-1 text-[13px] text-muted">{previewLine(preview)}</p>
          {preview.exists ? <p className="mt-1 text-[13px] text-warning">{EXISTS_NOTE}</p> : null}
        </div>
      ) : null}
      {error ? (
        <p role="alert" className="text-[13px] text-danger">
          {error}
        </p>
      ) : null}
      <DialogFooter>
        <Button type="button" variant="secondary" disabled={busy} onClick={onClose}>
          Cancel
        </Button>
        {preview ? (
          <Button type="button" disabled={busy} onClick={() => void add()}>
            Import
          </Button>
        ) : (
          <Button type="submit" disabled={busy || !url.trim()}>
            Look at it
          </Button>
        )}
      </DialogFooter>
    </form>
  );
}

export function ImportDialog({ open, onOpenChange }: { open: boolean; onOpenChange: (open: boolean) => void }) {
  return (
    <Dialog open={open} onOpenChange={onOpenChange}>
      <DialogContent className="sm:max-w-lg">
        <Form onClose={() => onOpenChange(false)} />
      </DialogContent>
    </Dialog>
  );
}
