"use client";

import { useCallback, useEffect, useRef, useState } from "react";
import Link from "next/link";
import { useRouter } from "next/navigation";
import { toast } from "sonner";
import { errorMessage } from "@/lib/api";
import {
  EMPTY_TEXT,
  EXAMPLES,
  POLL_EVERY_MS,
  composerLocked,
  getEvents,
  getThread,
  isActiveJob,
  listThreads,
  mergeMessages,
  sendMessage,
  startThread,
  stopJob,
  threadHref,
  type Job,
  type Msg,
  type ThreadSummary,
} from "@/lib/assistant";
import { deleteThreadMemories, notifyIfMemoryMessages } from "@/lib/memory";
import { ConfirmDialog } from "@/components/studio/confirm-dialog";
import { Switch } from "@/components/ui/switch";
import { Button } from "@/components/ui/button";
import { cn } from "@/lib/utils";
import { AssistantComposerView } from "./composer-view";
import { MessageView } from "./message-view";

export function EmptyState({ onPick }: { onPick: (text: string) => void }) {
  return (
    <div className="mx-auto flex max-w-[560px] flex-col items-center gap-4 py-16 text-center">
      <p className="text-xl font-semibold text-text">{EMPTY_TEXT}</p>
      <ul className="flex w-full flex-col gap-2">
        {EXAMPLES.map((e) => (
          <li key={e}>
            <button
              type="button"
              onClick={() => onPick(e)}
              className="w-full rounded-card border border-border bg-surface px-4 py-3 text-left text-[15px] text-text hover:bg-surface-muted focus-visible:ring-2 focus-visible:ring-primary focus-visible:outline-none"
            >
              {e}
            </button>
          </li>
        ))}
      </ul>
    </div>
  );
}

export function ThreadList({ threads, current }: { threads: ThreadSummary[] | null; current?: string }) {
  return (
    <nav aria-label="Conversations" className="flex flex-col gap-1">
      <Link
        href="/assistant"
        className="rounded-button px-3 py-2 text-[15px] font-medium text-primary-ink hover:bg-surface-muted"
      >
        New chat
      </Link>
      {(threads ?? []).map((t) => (
        <Link
          key={t.id}
          href={threadHref(t.id)}
          aria-current={t.id === current ? "page" : undefined}
          className={cn(
            "flex items-center gap-2 truncate rounded-button px-3 py-2 text-[14px] text-text hover:bg-surface-muted",
            t.id === current && "bg-surface-muted font-medium",
          )}
        >
          <span className="truncate">{t.title || "New chat"}</span>
          {t.private ? <span className="shrink-0 text-xs text-muted">Private</span> : null}
          {t.active ? <span aria-label="Working" className="size-1.5 shrink-0 rounded-full bg-primary" /> : null}
        </Link>
      ))}
    </nav>
  );
}

/** The chat. With no `threadId` it is the empty state; the first message starts a thread. */
export function AssistantChat({ threadId }: { threadId?: string }) {
  const router = useRouter();
  const [messages, setMessages] = useState<Msg[]>([]);
  const [job, setJob] = useState<Job | null>(null);
  const [threads, setThreads] = useState<ThreadSummary[] | null>(null);
  const [error, setError] = useState<string | null>(null);
  const [loaded, setLoaded] = useState(!threadId);
  const [isPrivate, setIsPrivate] = useState(false);
  const [forgetting, setForgetting] = useState(false);
  const last = useRef<string | undefined>(undefined);
  const bottom = useRef<HTMLDivElement>(null);

  const refreshThreads = useCallback(() => {
    listThreads().then(setThreads, () => {});
  }, []);
  useEffect(() => refreshThreads(), [refreshThreads, threadId]);

  useEffect(() => {
    if (!threadId) return;
    let live = true;
    getThread(threadId).then(
      (t) => {
        if (!live) return;
        setMessages(t.messages);
        setJob(t.job);
        setIsPrivate(!!t.private);
        last.current = t.messages[t.messages.length - 1]?.id;
        setLoaded(true);
      },
      (e) => {
        if (!live) return;
        setError(errorMessage(e, "That conversation couldn't load."));
        setLoaded(true);
      },
    );
    return () => {
      live = false;
    };
  }, [threadId]);

  const active = isActiveJob(job);
  useEffect(() => {
    if (!threadId || !active) return;
    const t = window.setInterval(() => {
      getEvents(threadId, last.current).then(
        (ev) => {
          notifyIfMemoryMessages(ev.messages);
          setMessages((m) => {
            const next = mergeMessages(m, ev.messages);
            last.current = next[next.length - 1]?.id;
            return next;
          });
          setJob(ev.job);
          if (!isActiveJob(ev.job)) refreshThreads();
        },
        () => {},
      );
    }, POLL_EVERY_MS);
    return () => window.clearInterval(t);
  }, [threadId, active, refreshThreads]);

  useEffect(() => {
    bottom.current?.scrollIntoView?.({ block: "end" });
  }, [messages.length]);

  async function send(text: string) {
    try {
      if (!threadId) {
        const r = await startThread(text, isPrivate);
        router.push(threadHref(r.thread_id));
        return;
      }
      const r = await sendMessage(threadId, text);
      const mine: Msg = {
        id: `local-${Date.now()}`,
        role: "user",
        kind: "text",
        body: { text },
        created_at: new Date().toISOString(),
      };
      setMessages((m) => [...m, mine]);
      setJob({ id: r.job_id, status: "running" });
    } catch (e) {
      toast(errorMessage(e, "Couldn't send that — try again."));
    }
  }
  async function stop() {
    if (!job) return;
    try {
      await stopJob(job.id);
      setJob({ ...job, status: "stopped" });
    } catch (e) {
      toast(errorMessage(e, "Couldn't stop that — try again."));
    }
  }

  return (
    <div className="mx-auto flex w-full max-w-[1100px] gap-6">
      <aside className="hidden w-56 shrink-0 md:block">
        <ThreadList threads={threads} current={threadId} />
      </aside>
      <section aria-label="Assistant" className="flex min-w-0 flex-1 flex-col gap-4">
        {threadId && loaded ? (
          <div className="flex items-center justify-between gap-2">
            {isPrivate ? <span className="text-[13px] font-medium text-muted">Private</span> : <span />}
            {!isPrivate ? (
              <Button variant="tertiary" size="sm" onClick={() => setForgetting(true)}>
                Delete what this chat taught
              </Button>
            ) : null}
          </div>
        ) : null}
        <div className="flex flex-col gap-3">
          {error ? (
            <p role="alert" className="text-[15px] text-danger">
              {error}
            </p>
          ) : null}
          {loaded && messages.length === 0 && !error ? <EmptyState onPick={(t) => void send(t)} /> : null}
          {messages.map((m) => (
            <MessageView key={m.id} msg={m} all={messages} />
          ))}
          {job?.status === "error" ? (
            <p role="alert" className="text-[15px] text-danger">
              {job.error || "That didn't work."}
            </p>
          ) : null}
          {job?.status === "stopped" ? <p className="text-[13px] text-muted">Stopped.</p> : null}
          <div ref={bottom} />
        </div>
        <div className="sticky bottom-0 bg-background pb-2">
          {!threadId ? (
            <label className="mb-2 flex items-center gap-2 px-1 text-[13px] text-muted">
              <Switch size="sm" checked={isPrivate} onCheckedChange={setIsPrivate} aria-label="Private chat" />
              Private chat: nothing from it is remembered
            </label>
          ) : null}
          <AssistantComposerView locked={composerLocked(job)} onSend={(t) => void send(t)} onStop={() => void stop()} />
        </div>
      </section>
      <ConfirmDialog
        open={forgetting}
        onOpenChange={setForgetting}
        title="Delete what this chat taught"
        description="Memories Zerolag saved from this chat will be deleted."
        confirmLabel="Delete"
        destructive
        onConfirm={async () => {
          if (!threadId) return;
          try {
            const r = await deleteThreadMemories(threadId);
            toast(r.deleted === 1 ? "Deleted 1 memory." : `Deleted ${r.deleted} memories.`);
          } catch (e) {
            toast(errorMessage(e));
          }
        }}
      />
    </div>
  );
}
