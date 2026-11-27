"use client";

import { useEffect, useRef, useState } from "react";
import Link from "next/link";
import { useParams } from "next/navigation";
import { ArrowLeft, MessageSquareDashed } from "lucide-react";
import { advanceDraft, approvePrd, getDraft, skipQuestion, type Draft } from "@/lib/data";
import { useStoreHydrated } from "@/lib/store";
import { DESKTOP, useMediaQuery } from "@/lib/use-media-query";
import { Composer } from "@/components/studio/composer";
import { Conversation, useReveal } from "@/components/studio/conversation";
import { BuildProgress } from "@/components/studio/build-progress";
import { PlanCard, PrdPanel } from "@/components/studio/prd-panel";
import { EmptyState } from "@/components/studio/empty-state";
import { LogoMark } from "@/components/studio/logo";
import { Skeleton } from "@/components/ui/skeleton";
import { prdPanelOpen } from "@/components/studio/prd-open";
import { toast } from "sonner";

const FAILED = "Something went wrong — try again";

const CHAT_PLACEHOLDER = "Message Zerolag Agent Studio…";
const CHANGES_PLACEHOLDER = "What should change?";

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

function DraftView({ initial }: { initial: Draft }) {
  const [draft, setDraft] = useState(initial);
  const [pending, setPending] = useState(false);
  /** plan version the reader closed; the panel opens again for a newer one */
  const [closedFor, setClosedFor] = useState<number | null>(null);
  const [viewing, setViewing] = useState(false);
  const composerRef = useRef<HTMLTextAreaElement>(null);
  const focusComposerOnClose = useRef(false);
  const desktop = useMediaQuery(DESKTOP);
  const { firstUnseen, streaming, markSeen } = useReveal(draft.messages);

  const prd = draft.prd;
  const reviewing = draft.status === "prd";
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
  const building = draft.status === "building" || draft.status === "ready";

  /** Runs a step; on failure shows a toast and resolves false so the control unlocks. */
  async function run(step: () => Promise<Draft>): Promise<boolean> {
    setPending(true);
    try {
      setDraft(await step());
      return true;
    } catch {
      toast(FAILED);
      return false;
    } finally {
      setPending(false);
    }
  }

  async function send(text: string) {
    const ok = await run(() => advanceDraft(draft.id, text));
    if (ok) setViewing(false);
    return ok;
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

  async function approve(): Promise<boolean> {
    try {
      await approvePrd(draft.id);
      const next = await getDraft(draft.id);
      closePanel();
      if (next) setDraft(next);
      return true;
    } catch {
      toast(FAILED);
      return false;
    }
  }

  async function refresh() {
    const next = await getDraft(draft.id);
    if (next) setDraft(next);
  }

  const placeholder =
    draft.status === "building"
      ? "Building your agent…"
      : draft.status === "ready"
        ? "Your agent is ready. Open it to keep going."
        : reviewing
          ? CHANGES_PLACEHOLDER
          : CHAT_PLACEHOLDER;

  return (
    <div className="-mb-8 flex h-[calc(100dvh-3.5rem)] flex-col">
      <Header title={prd?.name ?? "New agent"} />
      <div className="flex min-h-0 flex-1 gap-6">
        <div className="flex min-w-0 flex-1 flex-col">
          <Conversation
            messages={draft.messages}
            firstUnseen={firstUnseen}
            markSeen={markSeen}
            busy={pending || streaming}
            onAnswer={(id) => run(() => advanceDraft(draft.id, id))}
            onSkip={() => run(() => skipQuestion(draft.id))}
            empty={<EmptyConversation />}
            footer={
              prd ? (
                <div className="flex flex-col gap-4 pl-11">
                  <PlanCard prd={prd} approved={!reviewing} onOpen={() => {
                      setClosedFor(null);
                      setViewing(true);
                    }} />
                  {building ? <BuildProgress draftId={draft.id} onReady={refresh} /> : null}
                </div>
              ) : null
            }
          />
          <div className="pt-2 pb-[max(1rem,env(safe-area-inset-bottom))]">
            <Composer
              variant="inline"
              inputRef={composerRef}
              className="mx-auto w-full max-w-[820px]"
              placeholder={placeholder}
              autoFocus
              busy={pending || streaming}
              disabled={building}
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

export default function Page() {
  const { draftId } = useParams<{ draftId: string }>();
  const hydrated = useStoreHydrated();
  const [state, setState] = useState<{ id: string; draft: Draft | null } | null>(null);

  useEffect(() => {
    if (!hydrated) return;
    let live = true;
    getDraft(draftId).then((draft) => live && setState({ id: draftId, draft }));
    return () => {
      live = false;
    };
  }, [hydrated, draftId]);

  if (!state || state.id !== draftId) {
    return (
      <div className="flex flex-col gap-4" aria-busy="true">
        <span className="sr-only">Loading the conversation…</span>
        <Skeleton className="h-7 w-40" />
        <Skeleton className="mx-auto h-24 w-full max-w-[820px] rounded-card" />
      </div>
    );
  }
  if (!state.draft) {
    return (
      <div>
        <Header title="New agent" />
        <div className="mx-auto mt-8 max-w-[820px]">
          <EmptyState
            icon={MessageSquareDashed}
            title="We couldn't find that conversation"
            body="Drafts last for this browser session. Start a new one and describe what you need."
            action={
              <Link
                href="/agents/new"
                className="inline-flex h-10 items-center rounded-button bg-primary-solid px-4 text-[15px] font-medium text-primary-foreground hover:bg-primary-solid-hover focus-visible:ring-2 focus-visible:ring-primary focus-visible:ring-offset-2 focus-visible:outline-none"
              >
                Start a new agent
              </Link>
            }
          />
        </div>
      </div>
    );
  }
  return <DraftView key={state.draft.id} initial={state.draft} />;
}
