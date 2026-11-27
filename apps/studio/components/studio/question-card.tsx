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

/**
 * A clarifying question in the conversation. Arrow keys move the selection;
 * a click, Enter or Space answers. Once answered the card stays, read only.
 */
export function QuestionCard({
  question,
  onAnswer,
  onSkip,
  busy = false,
}: {
  question: DraftQuestion;
  onAnswer: (optionId: string) => void;
  onSkip: () => void;
  busy?: boolean;
}) {
  const titleId = useId();
  const answered = question.answer !== undefined;
  const matched = question.options.some((o) => o.id === question.answer);
  const [selected, setSelected] = useState("");
  const committed = useRef(false);
  const locked = answered || busy;

  function commit(id: string) {
    if (locked || committed.current) return;
    committed.current = true;
    setSelected(id);
    onAnswer(id);
  }

  return (
    <div className="rounded-card border border-border bg-surface p-4 motion-safe:animate-in motion-safe:fade-in-0 motion-safe:duration-200">
      <p id={titleId} className="text-[15px] font-semibold text-text">
        {question.text}
      </p>
      <RadioGroupPrimitive.Root
        aria-labelledby={titleId}
        value={answered ? (matched ? question.answer : "") : selected}
        onValueChange={setSelected}
        disabled={locked}
        className="mt-3 flex flex-col gap-2"
      >
        {question.options.map((o) => {
          const Icon = ICONS[o.id] ?? MessageSquare;
          return (
            <RadioGroupPrimitive.Item
              key={o.id}
              value={o.id}
              onClick={(e) => {
                if (e.detail > 0) commit(o.id);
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
                "disabled:cursor-default disabled:hover:bg-surface data-[state=unchecked]:disabled:text-muted data-[state=checked]:disabled:hover:bg-primary-soft",
              )}
            >
              <Icon className="size-4 shrink-0" aria-hidden="true" />
              <span className="flex-1">{o.label}</span>
              <span
                aria-hidden="true"
                className="flex size-4 shrink-0 items-center justify-center rounded-full border border-input group-data-[state=checked]:border-primary group-data-[state=checked]:bg-primary-solid"
              >
                <span className="size-1.5 rounded-full bg-primary-foreground opacity-0 group-data-[state=checked]:opacity-100" />
              </span>
            </RadioGroupPrimitive.Item>
          );
        })}
      </RadioGroupPrimitive.Root>
      {!answered ? (
        <div className="mt-3 flex items-center justify-between gap-3">
          <p className="text-[13px] text-muted">Pick one, or type your own answer below.</p>
          <button
            type="button"
            onClick={onSkip}
            disabled={busy}
            className="rounded-button px-1 text-[13px] font-medium text-primary-ink underline-offset-4 hover:underline focus-visible:ring-2 focus-visible:ring-primary focus-visible:outline-none disabled:opacity-50"
          >
            Skip
          </button>
        </div>
      ) : !matched ? (
        <p className="mt-3 text-[13px] text-muted">{question.answer === "" ? "Skipped" : "Answered in the chat"}</p>
      ) : null}
    </div>
  );
}
