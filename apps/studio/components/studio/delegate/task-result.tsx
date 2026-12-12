"use client";

import { useState } from "react";
import { Check, Copy, Pencil } from "lucide-react";
import { toast } from "sonner";
import { errorMessage } from "@/lib/api";
import { str, type Msg } from "@/lib/assistant";
import { copyText, resultSources } from "@/lib/delegate";
import { addMemory } from "@/lib/memory";
import { ResultBody } from "@/components/studio/result-body";
import { Button } from "@/components/ui/button";
import { Textarea } from "@/components/ui/textarea";

const CORRECTION_MAX = 300;

/** "Correct this": what should be different next time, saved to Memory. */
function Correct() {
  const [open, setOpen] = useState(false);
  const [text, setText] = useState("");
  const [busy, setBusy] = useState(false);
  const [saved, setSaved] = useState(false);
  async function save() {
    const t = text.trim();
    if (!t || busy) return;
    setBusy(true);
    try {
      await addMemory(t, "correction");
      setSaved(true);
      setOpen(false);
      setText("");
    } catch (e) {
      toast(errorMessage(e, "Couldn't save that — try again."));
    } finally {
      setBusy(false);
    }
  }
  if (saved)
    return (
      <p role="status" className="flex items-center gap-1.5 text-[13px] font-medium text-success">
        <Check className="size-4" aria-hidden="true" />
        Saved to Memory
      </p>
    );
  if (!open)
    return (
      <Button variant="tertiary" size="sm" onClick={() => setOpen(true)}>
        <Pencil aria-hidden="true" />
        Correct this
      </Button>
    );
  return (
    <form
      className="flex w-full flex-col gap-2"
      onSubmit={(e) => {
        e.preventDefault();
        void save();
      }}
    >
      <label htmlFor="dg-fix" className="text-[13px] font-medium text-text">
        What should be different next time?
      </label>
      <Textarea
        id="dg-fix"
        value={text}
        maxLength={CORRECTION_MAX}
        autoFocus
        placeholder="For example: put the numbers first, and keep it to five bullets"
        onChange={(e) => setText(e.target.value)}
      />
      <div className="flex flex-wrap items-center gap-2">
        <small className="flex-1 text-[12.5px] text-muted">Saved to Memory, so the next task starts with it.</small>
        <Button type="button" variant="tertiary" size="sm" onClick={() => setOpen(false)}>
          Cancel
        </Button>
        <Button type="submit" size="sm" disabled={!text.trim() || busy}>
          Save
        </Button>
      </div>
    </form>
  );
}

/** A result: the answer with its sources (`ResultBody`), Copy (the text and its sources) and,
 *  unless the task is private, Correct this. */
export function TaskResult({ msg, isPrivate }: { msg: Msg; isPrivate: boolean }) {
  async function copy() {
    try {
      await navigator.clipboard.writeText(copyText(str(msg.body.text), resultSources(msg)));
      toast("Copied.");
    } catch {
      toast("Couldn't copy here. Select the text instead.");
    }
  }
  return (
    <article aria-label="Result" className="overflow-hidden rounded-card border border-border bg-surface">
      <div className="flex flex-wrap items-center justify-between gap-2 border-b border-border py-2.5 pr-3.5 pl-5">
        <p className="font-mono text-[12px] text-ink-3">Result</p>
        <Button variant="tertiary" size="sm" onClick={() => void copy()}>
          <Copy aria-hidden="true" />
          Copy
        </Button>
      </div>
      <ResultBody msg={msg} className="max-w-[74ch] px-5 pt-5 pb-2 sm:px-7 sm:pt-6" sourcesClassName="mx-3.5" />
      {!isPrivate ? (
        <div className="flex flex-wrap items-center gap-2 px-3.5 pt-2 pb-3.5">
          <Correct />
        </div>
      ) : (
        <div className="pb-3.5" />
      )}
    </article>
  );
}
