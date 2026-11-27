"use client";

import { useId, useRef, useState } from "react";
import { RadioGroup as RadioGroupPrimitive } from "radix-ui";
import {
  AlignLeft,
  Briefcase,
  CodeXml,
  MessageCircleMore,
  MessageSquare,
  ShoppingBag,
  Smile,
  type LucideIcon,
} from "lucide-react";
import type { DraftQuestion } from "@/lib/data";
import { cn } from "@/lib/utils";

const ICONS: Record<string, LucideIcon> = {
  shopify: ShoppingBag,
  "custom-api": CodeXml,
  later: MessageCircleMore,
  friendly: Smile,
  professional: Briefcase,
  concise: AlignLeft,
};

const ARROWS = new Set(["ArrowUp", "ArrowDown", "ArrowLeft", "ArrowRight"]);
/** a click this soon after an arrow key is the roving focus moving, not a choice */
const ARROW_CLICK_MS = 500;

/**
 * A clarifying question in the conversation. Arrow keys move a pending
 * selection (dashed, with a hint); any click, Enter or Space answers. Once
 * answered the card stays, read only.
 */
export function QuestionCard({
  question,
  onAnswer,
  onSkip,
  busy = false,
}: {
  question: DraftQuestion;
  /** resolve false (or reject) to unlock the card again */
  onAnswer: (optionId: string) => void | boolean | Promise<void | boolean>;
  onSkip: () => void | boolean | Promise<void | boolean>;
  busy?: boolean;
}) {
  const titleId = useId();
  const hintId = useId();
  const answered = question.answer !== undefined;
  const matched = question.options.some((o) => o.id === question.answer);
  const skipped = question.answer === "" || question.answer?.trim().toLowerCase() === "skip";
  const [selected, setSelected] = useState("");
  const [sending, setSending] = useState(false);
  const arrowAt = useRef(-Infinity);
  const inFlight = useRef(false);
  const locked = answered || busy || sending;
  const pending = !answered && !sending && selected !== "";

  async function settle(work: () => void | boolean | Promise<void | boolean>) {
    if (locked || inFlight.current) return;
    inFlight.current = true;
    setSending(true);
    let ok = false;
    try {
      ok = (await work()) !== false;
    } catch {
      ok = false;
    }
    inFlight.current = false;
    if (!ok) setSending(false);
  }

  function commit(id: string) {
    setSelected(id);
    void settle(() => onAnswer(id));
  }

  return (
    <div className="rounded-card border border-border bg-surface p-4 motion-safe:animate-in motion-safe:fade-in-0 motion-safe:duration-200">
      <p id={titleId} className="text-[15px] font-semibold text-text">
        {question.text}
      </p>
      <RadioGroupPrimitive.Root
        aria-labelledby={titleId}
        aria-describedby={answered ? undefined : hintId}
        value={answered ? (matched ? question.answer : "") : selected}
        onValueChange={setSelected}
        disabled={locked}
        onKeyDown={(e) => {
          if (ARROWS.has(e.key)) arrowAt.current = performance.now();
        }}
        onPointerDown={() => {
          arrowAt.current = -Infinity;
        }}
        className="mt-3 flex flex-col gap-2"
      >
        {question.options.map((o) => {
          const Icon = ICONS[o.id] ?? MessageSquare;
          return (
            <RadioGroupPrimitive.Item
              key={o.id}
              value={o.id}
              data-pending={pending && selected === o.id ? "" : undefined}
              onClick={() => {
                const byArrow = performance.now() - arrowAt.current < ARROW_CLICK_MS;
                arrowAt.current = -Infinity;
                if (!byArrow) commit(o.id);
              }}
              onFocus={() => {
                // selection follows arrow-key focus, without answering
                if (performance.now() - arrowAt.current < ARROW_CLICK_MS) setSelected(o.id);
              }}
              onKeyDown={(e) => {
                if (e.key === "Enter" || e.key === " ") {
                  e.preventDefault();
                  commit(o.id);
                }
              }}
              className={cn(
                "group flex h-11 w-full items-center gap-3 rounded-input border border-border bg-surface px-3 text-left text-[15px] font-medium text-text transition-colors duration-150 outline-none",
                "hover:bg-surface-muted focus-visible:ring-2 focus-visible:ring-primary data-[state=checked]:border-primary data-[state=checked]:bg-primary-soft",
                "data-[pending]:data-[state=checked]:border-dashed data-[pending]:data-[state=checked]:bg-surface",
                "disabled:cursor-default disabled:hover:bg-surface data-[state=unchecked]:disabled:text-muted data-[state=checked]:disabled:hover:bg-primary-soft",
              )}
            >
              <Icon className="size-4 shrink-0" aria-hidden="true" />
              <span className="flex-1">{o.label}</span>
              <span
                aria-hidden="true"
                className="flex size-4 shrink-0 items-center justify-center rounded-full border border-input group-data-[state=checked]:border-primary group-data-[state=checked]:bg-primary-solid group-data-[pending]:group-data-[state=checked]:bg-surface"
              >
                <span className="size-1.5 rounded-full bg-primary-foreground opacity-0 group-data-[state=checked]:opacity-100 group-data-[pending]:group-data-[state=checked]:bg-primary" />
              </span>
            </RadioGroupPrimitive.Item>
          );
        })}
      </RadioGroupPrimitive.Root>
      {!answered ? (
        <div className="mt-3 flex items-center justify-between gap-3">
          <p id={hintId} className="text-[13px] text-muted">
            {pending
              ? "Press Enter to choose"
              : question.allowOther === false
                ? "Pick one."
                : "Pick one, or type your own answer below."}
          </p>
          <button
            type="button"
            onClick={() => void settle(onSkip)}
            disabled={locked}
            className="rounded-button px-1 text-[13px] font-medium text-primary-ink underline-offset-4 hover:underline focus-visible:ring-2 focus-visible:ring-primary focus-visible:outline-none disabled:opacity-50"
          >
            Skip
          </button>
        </div>
      ) : !matched ? (
        <p className="mt-3 text-[13px] text-muted">{skipped ? "Skipped" : "Answered in the chat"}</p>
      ) : null}
    </div>
  );
}
