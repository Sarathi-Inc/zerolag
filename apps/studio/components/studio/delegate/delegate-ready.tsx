"use client";

import { useEffect, useRef, useState, type ReactNode } from "react";
import Link from "next/link";
import { useRouter } from "next/navigation";
import { ArrowUp, Brain, CalendarDays, Check, Clock, MessagesSquare, Search, Mail, type LucideIcon } from "lucide-react";
import { toast } from "sonner";
import { errorMessage } from "@/lib/api";
import { RECENT_THREADS, getThread, listThreads, startThread, threadHref } from "@/lib/assistant";
import { HISTORY_HREF, isAsking, readSeen, unseenFinished } from "@/lib/delegate";
import { getMemorySettings, listMemories } from "@/lib/memory";
import { Switch } from "@/components/ui/switch";
import { RunningPill, type Pill } from "./running-pill";

export const READY_EXAMPLES: { tag: string; icon: LucideIcon; text: string; uses: string }[] = [
  {
    tag: "Brief me",
    icon: CalendarDays,
    text: "Prepare a one-page brief for my next meeting: our recent emails with the people in it and their latest news on the web.",
    uses: "Calendar · Gmail · Web",
  },
  {
    tag: "Chase",
    icon: Mail,
    text: "Find invoices that are more than 30 days overdue, and draft a reminder for each for my OK.",
    uses: "Accounting · Gmail",
  },
  {
    tag: "Research",
    icon: Search,
    text: "Compare our pricing with our three closest competitors' public pricing pages, in one table.",
    uses: "Web · Browser",
  },
  {
    tag: "Catch up",
    icon: MessagesSquare,
    text: "Read this week's messages in our team channel and tell me what's waiting on me.",
    uses: "Slack",
  },
];

/** The example cards: each one puts its text in the box, to change before starting. */
export function ExampleCards({ onPick }: { onPick: (text: string) => void }) {
  return (
    <div className="grid grid-cols-1 gap-3.5 sm:grid-cols-2 min-[1120px]:grid-cols-4">
      {READY_EXAMPLES.map((e) => (
        <button
          key={e.tag}
          type="button"
          onClick={() => onPick(e.text)}
          className="flex flex-col gap-3.5 rounded-card border border-border bg-surface p-[18px] text-left transition-[transform,box-shadow] duration-300 hover:-translate-y-0.5 hover:shadow-[var(--shadow-float-value)] focus-visible:ring-2 focus-visible:ring-primary focus-visible:outline-none sm:min-h-[200px]"
        >
          <span className="flex items-center gap-2.5 font-mono text-[12px] font-semibold text-primary-ink">
            <span className="grid size-[30px] place-items-center rounded-[10px] bg-primary-soft">
              <e.icon className="size-4" aria-hidden="true" />
            </span>
            {e.tag}
          </span>
          <span className="flex-1 text-[14.5px] leading-normal font-medium tracking-[-0.01em] text-pretty text-text">
            {e.text}
          </span>
          <small className="font-mono text-[11.5px] text-ink-3">{e.uses}</small>
        </button>
      ))}
    </div>
  );
}

function Mini({ children }: { children: ReactNode }) {
  return (
    <div
      aria-hidden="true"
      className="mt-5 grid gap-[7px] rounded-[14px] border border-border bg-background p-3 text-[12.5px] text-muted"
    >
      {children}
    </div>
  );
}

const Num = ({ n }: { n: number }) => (
  <span className="inline-grid h-[18px] min-w-5 place-items-center rounded-md bg-primary-soft px-1 font-mono text-[10.5px] font-semibold text-primary-ink">
    {n}
  </span>
);

function HowItWorks() {
  const col = "flex flex-col p-6";
  return (
    <ol className="grid grid-cols-1 rounded-card border border-border bg-surface md:grid-cols-3 md:divide-x md:divide-border max-md:divide-y max-md:divide-border">
      <li className={col}>
        <span className="font-mono text-[12px] font-semibold text-primary-ink">01</span>
        <b className="mt-3.5 text-[17px] tracking-[-0.02em] text-text">It plans first</b>
        <p className="mt-1.5 flex-1 text-[14px] leading-relaxed text-muted">
          You see the plan before any step runs, and you can stop it at any point.
        </p>
        <Mini>
          <span className="flex items-center gap-2">
            <Check className="size-3.5 text-success" />
            Find what&apos;s needed
          </span>
          <span className="flex items-center gap-2">
            <Check className="size-3.5 text-success" />
            Read the emails
          </span>
          <span className="flex items-center gap-2 font-semibold text-text">
            <span className="size-3.5 rounded-full border-2 border-primary-soft border-t-primary motion-safe:animate-spin" />
            Check the latest news
          </span>
        </Mini>
      </li>
      <li className={col}>
        <span className="font-mono text-[12px] font-semibold text-primary-ink">02</span>
        <b className="mt-3.5 text-[17px] tracking-[-0.02em] text-text">It asks before it acts</b>
        <p className="mt-1.5 flex-1 text-[14px] leading-relaxed text-muted">
          Sending, paying, posting and deleting wait for your OK. Reading doesn&apos;t.
        </p>
        <Mini>
          <span className="flex flex-wrap items-center justify-between gap-2">
            <b className="font-semibold text-text">Send the agenda to 4 guests?</b>
            <span className="flex gap-1.5">
              <span className="rounded-button bg-primary-solid px-2.5 py-0.5 text-[11.5px] font-semibold text-primary-foreground">
                Approve
              </span>
              <span className="rounded-button border border-border px-2.5 py-0.5 text-[11.5px] font-semibold">Edit</span>
            </span>
          </span>
        </Mini>
      </li>
      <li className={col}>
        <span className="font-mono text-[12px] font-semibold text-primary-ink">03</span>
        <b className="mt-3.5 text-[17px] tracking-[-0.02em] text-text">It shows its work</b>
        <p className="mt-1.5 flex-1 text-[14px] leading-relaxed text-muted">
          Every result comes with its sources and its steps, so checking it takes seconds.
        </p>
        <Mini>
          <span className="flex items-center gap-2 truncate">
            <Num n={1} />
            Gmail · an email thread
          </span>
          <span className="flex items-center gap-2 truncate">
            <Num n={2} />
            Calendar · the meeting
          </span>
          <span className="flex items-center gap-2 truncate">
            <Num n={3} />
            Web · a news article
          </span>
        </Mini>
      </li>
    </ol>
  );
}

export interface ReadyViewProps {
  text: string;
  onText: (text: string) => void;
  onSend: () => void;
  isPrivate: boolean;
  onPrivate: (on: boolean) => void;
  /** active memories; null when memory is off (or not known) */
  memories: number | null;
  /** the active tasks (waiting first), else the latest finished one not yet opened */
  pills: Pill[];
  busy: boolean;
}

/** Delegate with nothing on the page: one box to hand something over. */
export function DelegateReadyView({ text, onText, onSend, isPrivate, onPrivate, memories, pills, busy }: ReadyViewProps) {
  const canSend = !!text.trim() && !busy;
  return (
    <div className="relative isolate flex flex-col items-center">
      <div
        aria-hidden="true"
        className="pointer-events-none absolute top-0 left-1/2 -z-10 h-[560px] w-full max-w-[1000px] -translate-x-1/2"
        style={{
          background:
            "radial-gradient(46% 50% at 50% 42%, color-mix(in srgb, var(--primary) 11%, transparent), transparent 72%)",
        }}
      />
      <div className="flex w-full max-w-[840px] flex-col items-center pt-2 text-center">
        {pills.length === 1 ? <RunningPill pill={pills[0]} /> : null}
        {pills.length > 1 ? (
          <ul aria-label="Tasks in progress" className="flex max-w-full flex-col items-center gap-2">
            {pills.map((p) => (
              <li key={p.id} className="max-w-full">
                <RunningPill pill={p} />
              </li>
            ))}
          </ul>
        ) : null}
        <p className="mt-7 font-mono text-[12.5px] font-medium text-ink-3 md:mt-10">Delegate</p>
        <h1 className="mt-3 text-[38px] leading-[1.02] font-bold tracking-[-0.05em] text-balance text-text md:text-[52px] lg:text-[64px]">
          Hand it over. <em>Consider it done.</em>
        </h1>
        <p className="mx-auto mt-[18px] max-w-[58ch] text-[15.5px] text-pretty text-muted md:text-[17px]">
          Describe the result you want. Zerolag plans the work, uses your apps, the web and a browser, and asks before
          anything is sent, paid for or deleted. You get the finished work, and how it got there.
        </p>
        <form
          onSubmit={(e) => {
            e.preventDefault();
            if (canSend) onSend();
          }}
          className="mt-[26px] w-full rounded-[24px] border border-border bg-surface p-3.5 text-left shadow-[var(--shadow-float-value)] focus-within:border-primary md:mt-9 md:rounded-[28px]"
        >
          <textarea
            aria-label="Describe the result you want"
            rows={3}
            value={text}
            disabled={busy}
            placeholder="What should be done? For example: prepare a one-page brief for my next meeting"
            onChange={(e) => onText(e.target.value)}
            onKeyDown={(e) => {
              if (e.key === "Enter" && !e.shiftKey && !e.nativeEvent.isComposing) {
                e.preventDefault();
                if (canSend) onSend();
              }
            }}
            className="block min-h-24 w-full resize-none bg-transparent px-2.5 pt-2.5 pb-2 text-[17px] leading-[1.45] tracking-[-0.015em] text-text outline-none placeholder:text-ink-3 md:min-h-[108px] md:text-[20px]"
          />
          <div className="flex items-center gap-3">
            <label className="flex flex-1 items-center gap-2 px-1 text-[13px] text-muted">
              <Switch size="sm" checked={isPrivate} onCheckedChange={onPrivate} />
              Private: nothing from this task is remembered
            </label>
            <span className="hidden text-[12px] text-ink-3 md:inline">
              <kbd className="font-mono">↵</kbd> to start
            </span>
            <button
              type="submit"
              aria-label="Start"
              disabled={!canSend}
              className="grid size-10 shrink-0 place-items-center rounded-button bg-primary-solid text-primary-foreground hover:bg-primary-solid-hover focus-visible:ring-2 focus-visible:ring-primary focus-visible:ring-offset-2 focus-visible:outline-none disabled:opacity-50"
            >
              <ArrowUp className="size-4" aria-hidden="true" />
            </button>
          </div>
        </form>
        <p className="mt-[18px] flex flex-wrap items-center justify-center gap-2 text-[13px] text-ink-3">
          <span>Uses your connected apps, the web and a browser</span>
          <span aria-hidden="true">·</span>
          <Link href="/connections" className="font-semibold text-muted underline-offset-[3px] hover:text-text hover:underline">
            Connections
          </Link>
          <span aria-hidden="true">·</span>
          <Link
            href={HISTORY_HREF}
            className="inline-flex items-center gap-1 font-semibold text-muted underline-offset-[3px] hover:text-text hover:underline"
          >
            <Clock className="size-3.5" aria-hidden="true" />
            History
          </Link>
          {memories != null ? (
            <>
              <span aria-hidden="true">·</span>
              <span>
                Remembers {memories} {memories === 1 ? "thing" : "things"} about you
              </span>
              <Link href="/memory" className="font-semibold text-muted underline-offset-[3px] hover:text-text hover:underline">
                Memory
              </Link>
            </>
          ) : null}
        </p>
      </div>

      <section aria-labelledby="dg-ex-h" className="mt-[52px] w-full max-w-[1060px] md:mt-[72px]">
        <div className="mb-3.5 flex flex-wrap items-baseline justify-between gap-2">
          <h2 id="dg-ex-h" className="text-[17px] font-bold tracking-tight text-text">
            Start from an example
          </h2>
          <span className="text-[13px] text-ink-3">It goes in the box above, so you can change it first</span>
        </div>
        <ExampleCards onPick={onText} />
      </section>

      <section aria-labelledby="dg-how-h" className="mt-14 w-full max-w-[1060px]">
        <h2 id="dg-how-h" className="mb-3.5 text-[17px] font-bold tracking-tight text-text">
          What happens when you hand something over
        </h2>
        <HowItWorks />
        <p className="mt-4 flex items-start gap-3 rounded-[18px] bg-surface-muted px-[18px] py-4 text-[14px] leading-relaxed text-muted">
          <Brain className="mt-[3px] size-4 shrink-0 text-text" aria-hidden="true" />
          <span>
            <b className="text-text">
              Every task is kept in{" "}
              <Link href={HISTORY_HREF} className="underline underline-offset-[3px] hover:text-primary-ink">
                History
              </Link>
              .
            </b>{" "}
            Each new task starts clean; what it learns about you stays in Memory.
          </span>
        </p>
      </section>
    </div>
  );
}

const DAY_MS = 24 * 60 * 60 * 1000;

/** A question counts as waiting on the person for 7 days (as Home's needs: QUESTION_OPEN in
 *  services/zerolag/zerolag/home/routes.py); the newest ended tasks of that window are checked. */
export const QUESTION_OPEN_MS = 7 * DAY_MS;
const ASKING_CHECKED = 10;

/** Every task that is running, waiting for an OK, or asking a question (from the newest ended
 *  ones of the last 7 days), those waiting on the person first (so a waiting OK or question is
 *  never hidden behind a second task); with none, the latest one that finished and wasn't
 *  opened. */
export async function findPills(): Promise<Pill[]> {
  const { threads } = await listThreads({ per: RECENT_THREADS });
  const since = new Date(Date.now() - DAY_MS).toISOString();
  const asksSince = Date.now() - QUESTION_OPEN_MS;
  const active = threads.filter((t) => t.active);
  const ended = threads.filter((t) => !t.active && Date.parse(t.updated_at) >= asksSince).slice(0, ASKING_CHECKED);
  const [running, asking] = await Promise.all([
    Promise.all(
      active.map(async (a): Promise<Pill> => {
        const t = await getThread(a.id);
        return { id: a.id, title: a.title, state: t.job?.status === "waiting" ? "waiting" : "working" };
      }),
    ),
    Promise.all(
      ended.map(async (e): Promise<Pill | null> => {
        const t = await getThread(e.id);
        return isAsking(t.job, t.messages) ? { id: e.id, title: e.title, state: "asking" } : null;
      }),
    ).then((ps) => ps.filter((p): p is Pill => !!p)),
  ]);
  const pills = [...running.filter((p) => p.state === "waiting"), ...asking, ...running.filter((p) => p.state !== "waiting")];
  if (pills.length) return pills;
  const recent = unseenFinished(threads, readSeen(), since);
  if (!recent) return [];
  const t = await getThread(recent.id);
  return t.job?.status === "done" && !isAsking(t.job, t.messages) ? [{ id: recent.id, title: recent.title, state: "done" }] : [];
}

/** Delegate's ready page: starting a task opens it on its own page. */
export function DelegateReady() {
  const router = useRouter();
  const [text, setText] = useState("");
  const [isPrivate, setIsPrivate] = useState(false);
  const [busy, setBusy] = useState(false);
  const [memories, setMemories] = useState<number | null>(null);
  const [pills, setPills] = useState<Pill[]>([]);
  const sending = useRef(false);

  useEffect(() => {
    let live = true;
    getMemorySettings()
      .then((s) => (s.memory_enabled ? listMemories().then((m) => m.count_active) : null))
      .then(
        (n) => live && setMemories(n),
        () => {},
      );
    findPills().then(
      (p) => live && setPills(p),
      () => {},
    );
    return () => {
      live = false;
    };
  }, []);

  async function send() {
    const t = text.trim();
    if (!t || sending.current) return;
    sending.current = true;
    setBusy(true);
    try {
      const r = await startThread(t, isPrivate);
      router.push(threadHref(r.thread_id));
    } catch (e) {
      sending.current = false;
      setBusy(false);
      toast(errorMessage(e, "Couldn't start that — try again."));
    }
  }

  return (
    <DelegateReadyView
      text={text}
      onText={setText}
      onSend={() => void send()}
      isPrivate={isPrivate}
      onPrivate={setIsPrivate}
      memories={memories}
      pills={pills}
      busy={busy}
    />
  );
}
