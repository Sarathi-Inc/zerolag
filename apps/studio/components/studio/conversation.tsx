"use client";

import { useCallback, useEffect, useRef, useState, type ReactNode } from "react";
import type { DraftMessage } from "@/lib/data";
import { Message } from "./message";
import { StreamingText } from "./streaming-text";
import { ChecklistSummary } from "./checklist-summary";
import { QuestionCard } from "./question-card";
import { RichText, plainText } from "./rich-text";
import { LogoMark } from "./logo";

const SEEN_KEY = "zl-studio-seen";

function readSeen(): Set<string> {
  try {
    return new Set(JSON.parse(window.sessionStorage.getItem(SEEN_KEY) ?? "[]") as string[]);
  } catch {
    return new Set();
  }
}

/**
 * Which assistant messages have been shown in full. New ones stream in one at
 * a time; ones already seen (e.g. after a refresh) appear at once.
 */
export function useReveal(messages: DraftMessage[]) {
  const [seen, setSeen] = useState<Set<string>>(readSeen);
  useEffect(() => {
    try {
      window.sessionStorage.setItem(SEEN_KEY, JSON.stringify([...seen]));
    } catch {
      /* storage unavailable: messages may stream again after a refresh */
    }
  }, [seen]);
  const markSeen = useCallback(
    (id: string) => setSeen((prev) => (prev.has(id) ? prev : new Set(prev).add(id))),
    [],
  );
  const firstUnseen = messages.findIndex((m) => m.role === "assistant" && !seen.has(m.id));
  return { firstUnseen, streaming: firstUnseen !== -1, markSeen };
}

export function Conversation({
  messages,
  firstUnseen,
  markSeen,
  onAnswer,
  onSkip,
  busy,
  empty,
  footer,
  thinking = false,
}: {
  messages: DraftMessage[];
  firstUnseen: number;
  markSeen: (id: string) => void;
  onAnswer: (optionId: string) => void | boolean | Promise<void | boolean>;
  onSkip: () => void | boolean | Promise<void | boolean>;
  busy: boolean;
  empty: ReactNode;
  footer?: ReactNode;
  /** a builder turn is running */
  thinking?: boolean;
}) {
  const logRef = useRef<HTMLDivElement>(null);
  const innerRef = useRef<HTMLDivElement>(null);
  const visible = firstUnseen === -1 ? messages : messages.slice(0, firstUnseen + 1);
  /** a card or checklist revealed live (not restored), announced once */
  const [announcement, setAnnouncement] = useState("");
  function revealed(m: DraftMessage) {
    markSeen(m.id);
    if (m.question) setAnnouncement(m.question.text);
    else if (m.checklist) setAnnouncement(`Proposed plan: ${m.checklist.join(". ")}.`);
  }

  // Stay pinned to the newest message unless the reader has scrolled up;
  // a new turn or card always brings the view back to the bottom.
  const pinned = useRef(true);
  const shownKey = `${visible.length}:${firstUnseen}:${footer ? 1 : 0}:${thinking ? 1 : 0}`;
  useEffect(() => {
    const log = logRef.current;
    if (!log) return;
    pinned.current = true;
    log.scrollTop = log.scrollHeight;
  }, [shownKey]);
  useEffect(() => {
    const log = logRef.current;
    const inner = innerRef.current;
    if (!log || !inner) return;
    const onScroll = () => {
      pinned.current = log.scrollHeight - log.scrollTop - log.clientHeight < 80;
    };
    const ro = new ResizeObserver(() => {
      if (pinned.current) log.scrollTop = log.scrollHeight;
    });
    ro.observe(inner);
    log.addEventListener("scroll", onScroll, { passive: true });
    return () => {
      ro.disconnect();
      log.removeEventListener("scroll", onScroll);
    };
  }, []);

  return (
    <>
      <p data-testid="announcer" aria-live="polite" className="sr-only">
        {announcement}
      </p>
      <div
        ref={logRef}
        role="log"
        aria-label="Conversation"
        // completed messages announce themselves (StreamingText); the log itself stays quiet
        aria-live="off"
        tabIndex={0}
        className="min-h-0 flex-1 overflow-y-auto rounded-card outline-none [overflow-anchor:none] focus-visible:ring-2 focus-visible:ring-primary"
      >
        <div ref={innerRef} className="mx-auto flex w-full max-w-[820px] flex-col gap-6 px-1 py-4 md:py-6">
          {messages.length === 0 ? empty : null}
          {visible.map((m, i) => {
            if (m.role === "user") {
              return (
                <Message key={m.id} role="user" author={m.author} via={m.via}>
                  {m.text}
                </Message>
              );
            }
            const revealing = i === firstUnseen;
            const continued = i > 0 && visible[i - 1].role === "assistant";
            return (
              <Message key={m.id} role="assistant" continued={continued}>
                {m.text || revealing ? (
                  <div className={m.text ? undefined : "sr-only"}>
                    <StreamingText
                      text={m.text}
                      animate={revealing}
                      render={(t) => <RichText text={t} />}
                      partial={plainText}
                      onDone={() => (revealing ? revealed(m) : markSeen(m.id))}
                    />
                  </div>
                ) : null}
                {!revealing && m.checklist ? <ChecklistSummary items={m.checklist} /> : null}
                {!revealing && m.question ? (
                  <QuestionCard question={m.question} onAnswer={onAnswer} onSkip={onSkip} busy={busy} />
                ) : null}
              </Message>
            );
          })}
          {thinking && firstUnseen === -1 ? <Thinking /> : null}
          {firstUnseen === -1 ? footer : null}
        </div>
      </div>
    </>
  );
}

/** The builder is working on a reply. */
function Thinking() {
  return (
    <div role="status" className="flex items-center gap-3 motion-safe:animate-in motion-safe:fade-in-0 motion-safe:duration-200">
      <span aria-hidden="true" className="flex size-8 shrink-0 items-center justify-center rounded-full bg-primary-soft">
        <LogoMark className="size-4 motion-safe:animate-pulse" />
      </span>
      <span className="text-[15px] text-muted">Thinking…</span>
    </div>
  );
}
