"use client";

import { useState } from "react";
import { Check, Copy, Pencil } from "lucide-react";
import { toast } from "sonner";
import { errorMessage } from "@/lib/api";
import { str, type Msg } from "@/lib/assistant";
import { resultSources } from "@/lib/delegate";
import { addMemory } from "@/lib/memory";
import { Markdown } from "@/components/studio/markdown";
import { Button } from "@/components/ui/button";
import { Textarea } from "@/components/ui/textarea";

const SAFE = /^https?:\/\//i;
const CORRECTION_MAX = 300;

function host(url: string): string {
  try {
    return new URL(url).hostname.replace(/^www\./, "");
  } catch {
    return "";
  }
}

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

/** A result: the answer with numbered source chips, its sources (links only for pages the task
 *  itself saw), Copy and, unless the task is private, Correct this. */
export function TaskResult({ msg, isPrivate }: { msg: Msg; isPrivate: boolean }) {
  const text = str(msg.body.text);
  const sources = resultSources(msg);
  const prefix = `src-${msg.id}`;
  async function copy() {
    try {
      await navigator.clipboard.writeText(text);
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
      <div className="max-w-[74ch] px-5 pt-5 pb-2 sm:px-7 sm:pt-6">
        <Markdown text={text} cite={sources.length ? { prefix, sources: sources.map((s) => s.n) } : undefined} />
      </div>
      {sources.length ? (
        <ol aria-label="Sources" className="mx-3.5 mt-4 grid gap-0.5 border-t border-border pt-3.5">
          {sources.map((s) => (
            <li
              key={s.n}
              id={`${prefix}-${s.n}`}
              className="grid scroll-mt-24 grid-cols-[24px_minmax(0,1fr)] items-center gap-2.5 rounded-[10px] px-2 py-1.5 text-[13px] text-muted target:bg-primary-soft target:text-text"
            >
              <span className="inline-grid h-[18px] min-w-5 place-items-center rounded-md bg-primary-soft px-1 font-mono text-[10.5px] font-semibold text-primary-ink">
                {s.n}
              </span>
              {s.url && SAFE.test(s.url) ? (
                <a
                  href={s.url}
                  target="_blank"
                  rel="noopener noreferrer"
                  className="min-w-0 truncate text-text underline-offset-2 hover:underline focus-visible:ring-2 focus-visible:ring-primary focus-visible:outline-none"
                >
                  {s.title}
                  {host(s.url) ? <span className="ml-2 font-mono text-[11.5px] text-ink-3">{host(s.url)}</span> : null}
                </a>
              ) : (
                <span className="min-w-0 truncate">{s.title}</span>
              )}
            </li>
          ))}
        </ol>
      ) : null}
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
