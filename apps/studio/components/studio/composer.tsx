"use client";

import { useCallback, useEffect, useId, useImperativeHandle, useLayoutEffect, useRef, useState, type Ref } from "react";
import { ArrowUp, BookOpen, CalendarClock, Globe, Layers, Paperclip, Plus, type LucideIcon } from "lucide-react";
import { toast } from "sonner";
import { cn } from "@/lib/utils";
import { LATER_LEVELS } from "@/lib/later-levels";
import { Tooltip, TooltipContent, TooltipTrigger } from "@/components/ui/tooltip";
import {
  DropdownMenu,
  DropdownMenuContent,
  DropdownMenuItem,
  DropdownMenuTrigger,
} from "@/components/ui/dropdown-menu";

const LINE_HEIGHT = 24;
const MAX_LINES = 8;

/** Documents aren't attached in chat: they go in an agent's Knowledge tab or the Knowledge page. */
export const ATTACH_TIP = "Add files in your agent's Knowledge tab once it's planned.";
/** Schedules are AI employees' routines: described in words, not picked from a menu. */
export const SCHEDULE_TIP = "Say when in your message, like “every Monday at 8”, to plan an AI employee.";
/** Browser work is an AI employee's too: described in words. */
export const BROWSER_TIP = "Name the website and what to do there in your message to plan an AI employee.";
export const KNOWLEDGE_TIP = "Company documents live on the Knowledge page. Name them when you describe your agent.";

const CHIPS: { label: string; tip: string; icon: LucideIcon }[] = [
  { label: "Attach", tip: ATTACH_TIP, icon: Paperclip },
  { label: "Knowledge", tip: KNOWLEDGE_TIP, icon: BookOpen },
  { label: "Browser", tip: BROWSER_TIP, icon: Globe },
  { label: "Skills", tip: `Skills arrive in ${LATER_LEVELS.skills.level}`, icon: Layers },
  { label: "Schedule", tip: SCHEDULE_TIP, icon: CalendarClock },
];

export interface ComposerProps {
  placeholder: string;
  chips?: boolean;
  /** Resolve to keep going; return false to get the text back, or reject to get it back with a generic error toast. */
  onSubmit: (text: string) => void | boolean | Promise<void | boolean>;
  autoFocus?: boolean;
  disabled?: boolean;
  /** Sending is paused (e.g. while a reply streams) but typing stays possible. */
  busy?: boolean;
  initialValue?: string;
  className?: string;
  /** "inline": one row with a + shortcut menu, for chat threads. */
  variant?: "default" | "inline";
  /** Exposes the textarea, e.g. to focus it from outside. */
  inputRef?: Ref<HTMLTextAreaElement>;
}

export function Composer({
  placeholder,
  chips = false,
  onSubmit,
  autoFocus,
  disabled,
  busy = false,
  initialValue = "",
  className,
  variant = "default",
  inputRef,
}: ComposerProps) {
  const [value, setValue] = useState(initialValue);
  const ref = useRef<HTMLTextAreaElement>(null);
  useImperativeHandle(inputRef, () => ref.current as HTMLTextAreaElement, []);
  const inline = variant === "inline";
  const id = useId();
  const canSend = !disabled && !busy && value.trim().length > 0;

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

  /** Clears at once (the message shows in the thread); puts the text back if sending fails. */
  async function send() {
    if (!canSend) return;
    const text = value;
    setValue("");
    // The failed text comes back only into an empty composer; if the person has
    // typed since, their new text stays and the old one is offered to copy.
    const restore = () => {
      if (ref.current && ref.current.value !== "") {
        toast("Your last message wasn't sent", {
          description: text,
          action: { label: "Copy", onClick: () => void navigator.clipboard?.writeText(text).catch(() => {}) },
        });
        return;
      }
      setValue(text);
    };
    try {
      // false: the caller has already explained the failure (e.g. a toast with the API detail)
      if ((await onSubmit(text.trim())) === false) restore();
    } catch {
      restore();
      toast("Couldn't start that — try again");
    }
  }

  const textarea = (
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
      className={cn(
        "block max-h-[194px] w-full resize-none bg-transparent text-[15px] text-text outline-none placeholder:text-muted disabled:cursor-not-allowed",
        inline ? "min-h-6 py-2" : "min-h-[48px]",
      )}
    />
  );

  const sendButton = (
    <button
      type="button"
      aria-label="Send"
      disabled={!canSend}
      onClick={send}
      className="flex size-10 shrink-0 items-center justify-center rounded-button bg-primary-solid text-primary-foreground transition-colors duration-150 hover:bg-primary-solid-hover focus-visible:ring-2 focus-visible:ring-primary focus-visible:ring-offset-2 focus-visible:ring-offset-background focus-visible:outline-none disabled:opacity-50"
    >
      <ArrowUp className="size-4" aria-hidden="true" />
    </button>
  );

  const frame = cn(
    "rounded-card border border-border bg-surface transition-colors duration-150 focus-within:border-primary focus-within:ring-2 focus-within:ring-primary/30",
    inline ? "flex items-end gap-2 p-2" : "p-4",
    className,
  );

  if (inline) {
    return (
      <div className={frame}>
        <DropdownMenu>
          <DropdownMenuTrigger asChild>
            <button
              type="button"
              aria-label="Add context"
              disabled={disabled}
              className="flex size-10 shrink-0 items-center justify-center rounded-button text-text transition-colors duration-150 hover:bg-surface-muted focus-visible:ring-2 focus-visible:ring-primary focus-visible:outline-none disabled:opacity-50"
            >
              <Plus className="size-4" aria-hidden="true" />
            </button>
          </DropdownMenuTrigger>
          <DropdownMenuContent
            align="start"
            side="top"
            onCloseAutoFocus={(e) => {
              e.preventDefault();
              ref.current?.focus();
            }}
          >
            {CHIPS.map(({ label, tip, icon: Icon }) => (
              <DropdownMenuItem key={label} aria-disabled="true" onSelect={(e) => e.preventDefault()} className="text-muted">
                <Icon aria-hidden="true" />
                <span className="flex flex-col">
                  {label}
                  <span className="text-xs">{tip}</span>
                </span>
              </DropdownMenuItem>
            ))}
          </DropdownMenuContent>
        </DropdownMenu>
        <label htmlFor={id} className="sr-only">
          {placeholder}
        </label>
        <div className="min-w-0 flex-1 border-l border-border pl-3">{textarea}</div>
        {sendButton}
      </div>
    );
  }

  return (
    <div className={frame}>
      <label htmlFor={id} className="sr-only">
        {placeholder}
      </label>
      {textarea}
      <div className="mt-3 flex items-center justify-between gap-3">
        <div className="flex min-w-0 flex-wrap gap-1.5">
          {chips
            ? CHIPS.map(({ label, tip, icon: Icon }) => (
                <Tooltip key={label}>
                  <TooltipTrigger asChild>
                    <button
                      type="button"
                      aria-disabled="true"
                      onClick={(e) => e.preventDefault()}
                      className="inline-flex h-8 cursor-not-allowed items-center gap-1.5 rounded-button border border-border bg-surface px-2.5 text-[13px] text-muted focus-visible:ring-2 focus-visible:ring-primary focus-visible:outline-none"
                    >
                      <Icon className="size-3.5" aria-hidden="true" />
                      {label}
                    </button>
                  </TooltipTrigger>
                  <TooltipContent>{tip}</TooltipContent>
                </Tooltip>
              ))
            : null}
        </div>
        {sendButton}
      </div>
    </div>
  );
}
