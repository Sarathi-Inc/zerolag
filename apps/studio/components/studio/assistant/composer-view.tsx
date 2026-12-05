"use client";

import { useState } from "react";
import { ArrowUp, Square } from "lucide-react";
import { Button } from "@/components/ui/button";

/** The Assistant's input: locked while a job runs or waits, with Stop. */
export function AssistantComposerView({
  locked,
  onSend,
  onStop,
  placeholder = "Ask me to do something…",
}: {
  locked: boolean;
  onSend: (text: string) => void;
  onStop: () => void;
  placeholder?: string;
}) {
  const [text, setText] = useState("");
  function submit() {
    const t = text.trim();
    if (!t || locked) return;
    onSend(t);
    setText("");
  }
  return (
    <form
      onSubmit={(e) => {
        e.preventDefault();
        submit();
      }}
      className="flex items-end gap-2 rounded-card border border-border bg-surface p-2"
    >
      <textarea
        aria-label="Message"
        value={text}
        disabled={locked}
        rows={1}
        placeholder={locked ? "Working on it…" : placeholder}
        onChange={(e) => setText(e.target.value)}
        onKeyDown={(e) => {
          if (e.key === "Enter" && !e.shiftKey) {
            e.preventDefault();
            submit();
          }
        }}
        className="max-h-40 min-h-10 flex-1 resize-none bg-transparent px-2 py-2 text-[15px] text-text outline-none placeholder:text-muted disabled:opacity-60"
      />
      {locked ? (
        <Button type="button" variant="secondary" onClick={onStop}>
          <Square aria-hidden="true" /> Stop
        </Button>
      ) : (
        <Button type="submit" size="icon" aria-label="Send" disabled={!text.trim()}>
          <ArrowUp aria-hidden="true" />
        </Button>
      )}
    </form>
  );
}
