"use client";

import { useCallback, useEffect, useRef, useState } from "react";
import Link from "next/link";
import { notFound, useParams } from "next/navigation";
import { ArrowLeft, CircleCheck, CloudOff } from "lucide-react";
import { toast } from "sonner";
import { ApiError, errorMessage } from "@/lib/api";
import {
  SKIP_REPLY,
  advanceDraft,
  approvePrd,
  getDraft,
  takeQueuedMessage,
  type Draft,
  type DraftMessage,
  type ModelTierName,
} from "@/lib/data";
import { DESKTOP, useMediaQuery } from "@/lib/use-media-query";
import { Composer } from "@/components/studio/composer";
import { Conversation, useReveal } from "@/components/studio/conversation";
import { PlanCard, PrdPanel } from "@/components/studio/prd-panel";
import { EmptyState } from "@/components/studio/empty-state";
import { LogoMark } from "@/components/studio/logo";
import { Button, buttonVariants } from "@/components/ui/button";
import { Skeleton } from "@/components/ui/skeleton";
import { prdPanelOpen } from "@/components/studio/prd-open";
import { cn } from "@/lib/utils";

const FAILED = "Something went wrong — try again.";
const APPROVED_TEXT = "Plan approved. Building and testing agents arrives in the next update of Zerolag.";

const CHAT_PLACEHOLDER = "Message Zerolag Agent Studio…";
const CHANGES_PLACEHOLDER = "What should change?";
const APPROVED_PLACEHOLDER = "This plan is approved.";

/** A turn whose reply hasn't landed (e.g. after a refresh mid-turn) is polled for this long. */
const POLL_MS = 1500;
const POLL_LIMIT_MS = 120_000;
/** Failed polls in a row (other than 401/404) that are retried before offering Retry. */
const POLL_RETRIES = 2;
const STILL_WORKING = "Still working — refresh in a moment.";

const detailOf = (e: unknown) => errorMessage(e, FAILED);

function Header({ title }: { title: string }) {
  return (
    <header className="flex items-center gap-2 pb-2">
      <Link
        href="/agents"
        aria-label="Back to agents"
        className="-ml-2 flex size-9 items-center justify-center rounded-button text-text transition-colors duration-150 hover:bg-surface-muted focus-visible:ring-2 focus-visible:ring-primary focus-visible:outline-none"
      >
        <ArrowLeft className="size-4" aria-hidden="true" />
      </Link>
      <h1 className="truncate text-xl font-semibold text-text">{title}</h1>
    </header>
  );
}

function EmptyConversation() {
  return (
    <div className="flex flex-col items-center px-4 pt-[12vh] text-center">
      <span className="flex size-12 items-center justify-center rounded-full bg-primary-soft">
        <LogoMark />
      </span>
      <h2 className="mt-4 text-xl font-semibold text-text">What would you like to build?</h2>
      <p className="mt-1 max-w-md text-[15px] text-muted">
        Describe the agent in plain English. I&apos;ll ask a few questions, then show you the plan before I build it.
      </p>
    </div>
  );
}

/** Shown once the plan is approved. No build exists yet in Level 1, so no progress is faked. */
function ApprovedCard() {
  return (
    <section
      aria-label="Plan approved"
      className="flex flex-col gap-3 rounded-card border border-border bg-surface p-4 motion-safe:animate-in motion-safe:fade-in-0 motion-safe:duration-200 sm:flex-row sm:items-center sm:p-5"
    >
      <CircleCheck className="size-5 shrink-0 text-success" aria-hidden="true" />
      <p className="flex-1 text-[15px] text-text">{APPROVED_TEXT}</p>
      <Link href="/agents" className={cn(buttonVariants({ variant: "secondary", size: "sm" }), "w-fit")}>
        Back to Agents
      </Link>
    </section>
  );
}

/** The person's last message has no reply yet: a turn is (or was) running on the server. */
const awaitingReply = (d: Draft) => d.status !== "approved" && d.messages.at(-1)?.role === "user";

/** A failure that says nothing about whether the server got the message: a 5xx (e.g. the
 *  proxy timing out on a long turn) or no response at all. */
const unknownOutcome = (e: unknown) => !(e instanceof ApiError) || e.status >= 500;

/** The server has stored `text` as a new message since the draft had `before` messages. */
const stored = (d: Draft, text: string, before: number) =>
  d.messages.length > before && d.messages.findLast((m) => m.role === "user")?.text === text;

function DraftView({
  initial,
  firstMessage,
  onLost,
}: {
  initial: Draft;
  firstMessage: string | null;
  /** the project can't be read any more (404) or the API is unreachable */
  onLost: (why: "missing" | "failed") => void;
}) {
  const [draft, setDraft] = useState(initial);
  /** the message being sent, shown at once while the builder works */
  const [sending, setSending] = useState<DraftMessage | null>(null);
  const [polling, setPolling] = useState(() => awaitingReply(initial));
  /** polling hit its limit while the server still had no reply */
  const [stalled, setStalled] = useState(false);
  /** plan version the reader closed; the panel opens again for a newer one */
  const [closedFor, setClosedFor] = useState<number | null>(null);
  const [viewing, setViewing] = useState(false);
  const composerRef = useRef<HTMLTextAreaElement>(null);
  const focusComposerOnClose = useRef(false);
  const inFlight = useRef(false);
  const desktop = useMediaQuery(DESKTOP);
  const messages = sending ? [...draft.messages, sending] : draft.messages;
  const { firstUnseen, streaming, markSeen } = useReveal(messages);

  const prd = draft.prd;
  const reviewing = draft.status === "prd";
  const approved = draft.status === "approved";
  const thinking = !!sending || polling;
  const panelOpen =
    !!prd &&
    prdPanelOpen({
      reviewing,
      streaming,
      version: prd.version,
      closedFor,
      viewing,
      // a newer version only comes from a change request on a plan already shown
      shownVersion: prd.version > 1 ? prd.version - 1 : null,
    });

  const before = draft.messages.length;
  /** Sends one message. On an API error: the detail as a toast, false so the text comes back. */
  const send = useCallback(
    async (text: string): Promise<boolean> => {
      if (inFlight.current) return false;
      inFlight.current = true;
      setStalled(false);
      setSending({ id: `local-${Date.now()}`, role: "user", text });
      try {
        const next = await advanceDraft(initial.id, text);
        setDraft(next);
        setViewing(false);
        return true;
      } catch (e) {
        if (unknownOutcome(e)) {
          // The message may have reached the server, whose turn runs on: show what it has.
          const now = await getDraft(initial.id).catch(() => null);
          if (now && stored(now, text, before)) {
            setDraft(now);
            setViewing(false);
            if (awaitingReply(now)) setPolling(true);
            return true;
          }
        }
        toast(detailOf(e));
        return false;
      } finally {
        inFlight.current = false;
        setSending(null);
      }
    },
    [initial.id, before],
  );

  // A description typed on Home arrives here, so it's sent with the conversation in view.
  const sentFirst = useRef(false);
  useEffect(() => {
    if (!firstMessage || sentFirst.current) return;
    sentFirst.current = true;
    void send(firstMessage);
  }, [firstMessage, send]);

  // After a refresh mid-turn, wait for the server's reply instead of offering a send that would be refused.
  useEffect(() => {
    if (!polling) return;
    let live = true;
    const started = Date.now();
    let failures = 0;
    let timer: ReturnType<typeof setTimeout>;
    const tick = async () => {
      try {
        const next = await getDraft(initial.id);
        if (!live) return;
        failures = 0;
        if (!awaitingReply(next)) {
          setDraft(next);
          setPolling(false);
          return;
        }
      } catch (e) {
        if (!live) return;
        // a 401 is already on its way to sign-in
        if (e instanceof ApiError && e.status === 401) return;
        const missing = e instanceof ApiError && e.status === 404;
        // a blip (a restart, a dropped connection) is retried a couple of times
        if (missing || ++failures > POLL_RETRIES) {
          setPolling(false);
          onLost(missing ? "missing" : "failed");
          return;
        }
      }
      if (!live) return;
      if (Date.now() - started > POLL_LIMIT_MS) {
        setPolling(false);
        setStalled(true);
      } else timer = setTimeout(tick, POLL_MS);
    };
    timer = setTimeout(tick, POLL_MS);
    return () => {
      live = false;
      clearTimeout(timer);
    };
  }, [polling, initial.id, onLost]);

  function answer(optionId: string) {
    const q = draft.messages.findLast((m) => m.question && m.question.answer === undefined)?.question;
    const label = q?.options.find((o) => o.id === optionId)?.label ?? optionId;
    return send(label);
  }

  function closePanel() {
    if (prd) setClosedFor(prd.version);
    setViewing(false);
  }

  function requestChanges() {
    if (desktop) {
      composerRef.current?.focus();
    } else {
      focusComposerOnClose.current = true;
      closePanel();
    }
  }

  async function approve(tierOverride?: ModelTierName): Promise<boolean> {
    try {
      const next = await approvePrd(draft.id, tierOverride);
      setClosedFor(next.prd?.version ?? null);
      setViewing(false);
      setDraft(next);
      return true;
    } catch (e) {
      toast(detailOf(e));
      // the plan may have moved on (e.g. approved in another tab): show what the server has
      getDraft(draft.id).then(setDraft, () => {});
      return false;
    }
  }

  const placeholder = approved ? APPROVED_PLACEHOLDER : reviewing ? CHANGES_PLACEHOLDER : CHAT_PLACEHOLDER;

  return (
    <div className="-mb-8 flex h-[calc(100dvh-3.5rem)] flex-col">
      <Header title={prd?.name ?? "New agent"} />
      <div className="flex min-h-0 flex-1 gap-6">
        <div className="flex min-w-0 flex-1 flex-col">
          <Conversation
            messages={messages}
            firstUnseen={firstUnseen}
            markSeen={markSeen}
            busy={thinking || streaming}
            thinking={thinking}
            onAnswer={answer}
            onSkip={() => send(SKIP_REPLY)}
            empty={<EmptyConversation />}
            footer={
              prd && !thinking ? (
                <div className="flex flex-col gap-4 pl-11">
                  <PlanCard
                    prd={prd}
                    approved={approved}
                    onOpen={() => {
                      setClosedFor(null);
                      setViewing(true);
                    }}
                  />
                  {approved ? <ApprovedCard /> : null}
                </div>
              ) : null
            }
          />
          <div className="pt-2 pb-[max(1rem,env(safe-area-inset-bottom))]">
            {stalled ? (
              <p role="status" className="mx-auto mb-2 w-full max-w-[820px] text-[13px] text-muted">
                {STILL_WORKING}
              </p>
            ) : null}
            <Composer
              variant="inline"
              inputRef={composerRef}
              className="mx-auto w-full max-w-[820px]"
              placeholder={placeholder}
              autoFocus
              busy={thinking || streaming}
              disabled={approved}
              onSubmit={send}
            />
          </div>
        </div>
        {prd ? (
          <PrdPanel
            prd={prd}
            open={panelOpen}
            onClose={closePanel}
            onApprove={reviewing ? approve : null}
            onRequestChanges={requestChanges}
            onCloseAutoFocus={(e) => {
              if (!focusComposerOnClose.current) return;
              focusComposerOnClose.current = false;
              e.preventDefault();
              composerRef.current?.focus();
            }}
          />
        ) : null}
      </div>
    </div>
  );
}

type Loaded = { id: string } & ({ draft: Draft; first: string | null } | { missing: true } | { failed: true });

export default function Page() {
  const { draftId } = useParams<{ draftId: string }>();
  const [state, setState] = useState<Loaded | null>(null);
  const [attempt, setAttempt] = useState(0);
  const onLost = useCallback(
    (why: "missing" | "failed") =>
      setState(why === "missing" ? { id: draftId, missing: true } : { id: draftId, failed: true }),
    [draftId],
  );

  useEffect(() => {
    let live = true;
    getDraft(draftId).then(
      (draft) => {
        // taken only once the project is known to be the reader's
        if (live) setState({ id: draftId, draft, first: takeQueuedMessage(draftId) });
      },
      (e) => {
        if (!live) return;
        if (e instanceof ApiError && e.status === 404) setState({ id: draftId, missing: true });
        else if (!(e instanceof ApiError && e.status === 401)) setState({ id: draftId, failed: true });
      },
    );
    return () => {
      live = false;
    };
  }, [draftId, attempt]);


  if (!state || state.id !== draftId) {
    return (
      <div className="flex flex-col gap-4" aria-busy="true">
        <span className="sr-only">Loading the conversation…</span>
        <Skeleton className="h-7 w-40" />
        <Skeleton className="mx-auto h-24 w-full max-w-[820px] rounded-card" />
      </div>
    );
  }
  if ("failed" in state) {
    return (
      <div>
        <Header title="New agent" />
        <div className="mx-auto mt-8 max-w-[820px]">
          <EmptyState
            icon={CloudOff}
            title="Can't reach Zerolag right now"
            body="Your conversation is saved. Check your connection and try again."
            action={
              <Button
                onClick={() => {
                  setState(null);
                  setAttempt((n) => n + 1);
                }}
              >
                Retry
              </Button>
            }
          />
        </div>
      </div>
    );
  }
  if ("missing" in state) notFound();
  return <DraftView key={state.draft.id} initial={state.draft} firstMessage={state.first} onLost={onLost} />;
}
