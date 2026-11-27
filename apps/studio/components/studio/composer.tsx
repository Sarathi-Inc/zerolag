"use client";

import { useCallback, useEffect, useId, useLayoutEffect, useRef, useState } from "react";
import { ArrowUp, BookOpen, CalendarClock, Globe, Layers, Paperclip, Plug, type LucideIcon } from "lucide-react";
import { toast } from "sonner";
import { cn } from "@/lib/utils";

const LINE_HEIGHT = 24;
const MAX_LINES = 8;

const CHIPS: { label: string; hint: string; icon: LucideIcon }[] = [
  { label: "Attach", hint: "Use the attached file: ", icon: Paperclip },
  { label: "Knowledge", hint: "Use my knowledge base: ", icon: BookOpen },
  { label: "Tools", hint: "Connect these tools: ", icon: Plug },
  { label: "Browser", hint: "Browse the web to: ", icon: Globe },
  { label: "Skills", hint: "Give it these skills: ", icon: Layers },
  { label: "Schedule", hint: "Run it on a schedule: ", icon: CalendarClock },
];

export interface ComposerProps {
  placeholder: string;
  chips?: boolean;
  /** Resolve to keep going; reject (or return false) to keep the text and show an error toast. */
  onSubmit: (text: string) => void | boolean | Promise<void | boolean>;
  autoFocus?: boolean;
  disabled?: boolean;
  initialValue?: string;
  className?: string;
}

export function Composer({
  placeholder,
  chips = false,
  onSubmit,
  autoFocus,
  disabled,
  initialValue = "",
  className,
}: ComposerProps) {
  const [value, setValue] = useState(initialValue);
  const ref = useRef<HTMLTextAreaElement>(null);
  const id = useId();
  const canSend = !disabled && value.trim().length > 0;

  const resize = useCallback(() => {
    const el = ref.current;
    if (!el) return;
    el.style.height = "auto";
    el.style.height = `${Math.min(el.scrollHeight, LINE_HEIGHT * MAX_LINES + 2)}px`;
  }, []);
  useLayoutEffect(resize, [value, resize]);

  useEffect(() => {
    if (autoFocus) {
      const el = ref.current;
      el?.focus();
      el?.setSelectionRange(el.value.length, el.value.length);
    }
  }, [autoFocus]);

  async function send() {
    if (!canSend) return;
    try {
      const ok = await onSubmit(value.trim());
      if (ok === false) throw new Error("rejected");
      setValue("");
    } catch {
      toast("Couldn't start that — try again");
    }
  }

  function addHint(hint: string) {
    setValue((v) => (v && !/\s$/.test(v) ? `${v} ${hint}` : `${v}${hint}`));
    ref.current?.focus();
  }

  return (
    <div
      className={cn(
        "rounded-card border border-border bg-surface p-4 transition-colors duration-150 focus-within:border-primary focus-within:ring-2 focus-within:ring-primary/30",
        className,
      )}
    >
      <label htmlFor={id} className="sr-only">
        {placeholder}
      </label>
      <textarea
        id={id}
        ref={ref}
        rows={1}
        value={value}
        disabled={disabled}
        placeholder={placeholder}
        onChange={(e) => setValue(e.target.value)}
        onKeyDown={(e) => {
          if (e.key !== "Enter" || e.shiftKey) return;
          if (e.nativeEvent.isComposing || e.keyCode === 229) return;
          e.preventDefault();
          send();
        }}
        style={{ lineHeight: `${LINE_HEIGHT}px` }}
        className="block max-h-[194px] min-h-[48px] w-full resize-none bg-transparent text-[15px] text-text outline-none placeholder:text-muted"
      />
      <div className="mt-3 flex items-center justify-between gap-3">
        <div className="flex min-w-0 flex-wrap gap-1.5">
          {chips
            ? CHIPS.map(({ label, hint, icon: Icon }) => (
                <button
                  key={label}
                  type="button"
                  disabled={disabled}
                  onClick={() => addHint(hint)}
                  className="inline-flex h-8 items-center gap-1.5 rounded-button border border-border bg-surface px-2.5 text-[13px] text-text transition-colors duration-150 hover:bg-surface-muted focus-visible:ring-2 focus-visible:ring-primary focus-visible:outline-none disabled:opacity-50"
                >
                  <Icon className="size-3.5" aria-hidden="true" />
                  {label}
                </button>
              ))
            : null}
        </div>
        <button
          type="button"
          aria-label="Send"
          disabled={!canSend}
          onClick={send}
          className="flex size-10 shrink-0 items-center justify-center rounded-button bg-primary-solid text-primary-foreground transition-colors duration-150 hover:bg-primary-solid-hover focus-visible:ring-2 focus-visible:ring-primary focus-visible:ring-offset-2 focus-visible:ring-offset-background focus-visible:outline-none disabled:opacity-50"
        >
          <ArrowUp className="size-4" aria-hidden="true" />
        </button>
      </div>
    </div>
  );
}
