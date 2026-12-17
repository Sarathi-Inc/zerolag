"use client";

import { Suspense, useEffect, useRef, useState } from "react";
import Link from "next/link";
import { useRouter, useSearchParams } from "next/navigation";
import { ArrowUp, Headset, NotebookText, PenLine, Tags, type LucideIcon } from "lucide-react";
import { toast } from "sonner";
import { errorMessage } from "@/lib/api";
import { listTemplates, startDraft } from "@/lib/data";
import type { Template } from "@/lib/data/types";
import { KINDS, NEW_AGENT_LEDE, NEW_AGENT_PLACEHOLDER } from "@/lib/new-agent";

const ICONS: Record<Template["icon"], LucideIcon> = {
  headset: Headset,
  pen: PenLine,
  tag: Tags,
  notes: NotebookText,
};

/** The one place to create: describe the work, or start from a template that fills the box. */
function NewAgent({ prompt }: { prompt: string }) {
  const router = useRouter();
  const [text, setText] = useState(prompt);
  const [busy, setBusy] = useState(false);
  const [templates, setTemplates] = useState<Template[]>([]);
  const box = useRef<HTMLTextAreaElement>(null);
  const sending = useRef(false);
  const canSend = !!text.trim() && !busy;

  useEffect(() => {
    let live = true;
    listTemplates().then(
      (t) => live && setTemplates(t),
      () => {},
    );
    return () => {
      live = false;
    };
  }, []);

  // Words handed in (⌘K, "New team"): the cursor waits at their end, ready to go on typing.
  useEffect(() => {
    const el = box.current;
    if (!prompt || !el) return;
    el.focus({ preventScroll: true });
    el.setSelectionRange(el.value.length, el.value.length);
  }, [prompt]);

  async function send() {
    const t = text.trim();
    if (!t || sending.current) {
      if (!t) box.current?.focus();
      return;
    }
    sending.current = true;
    setBusy(true);
    try {
      const id = await startDraft(t);
      router.push(`/agents/new/${id}`);
    } catch (e) {
      sending.current = false;
      setBusy(false);
      toast(errorMessage(e, "Couldn't start a new agent — try again."));
    }
  }

  function pick(prompt: string) {
    setText(prompt);
    const el = box.current;
    if (!el) return;
    el.focus({ preventScroll: true });
    const reduce = window.matchMedia?.("(prefers-reduced-motion: reduce)").matches;
    el.scrollIntoView?.({ block: "center", behavior: reduce ? "auto" : "smooth" });
  }

  return (
    <div className="mx-auto w-full max-w-[1100px] pt-6 pb-16 md:pt-8">
      <nav aria-label="Breadcrumb" className="flex items-center gap-2 text-[13px] text-muted">
        <Link href="/agents" className="hover:text-text hover:underline">
          AI employees
        </Link>
        <span aria-hidden="true">/</span>
        <span aria-current="page" className="text-text">
          New agent
        </span>
      </nav>
      <header className="mt-4">
        <h1 className="text-[30px] leading-[1.08] font-bold tracking-[-0.04em] text-text md:text-[38px]">New agent</h1>
        <p className="mt-3 max-w-[62ch] text-[16.5px] text-pretty text-muted">{NEW_AGENT_LEDE}</p>
      </header>

      <form
        onSubmit={(e) => {
          e.preventDefault();
          void send();
        }}
        className="mt-8 w-full rounded-[24px] border border-border bg-surface p-3.5 shadow-[var(--shadow-float-value)] focus-within:border-primary"
      >
        <textarea
          ref={box}
          aria-label="Describe the work"
          rows={3}
          value={text}
          disabled={busy}
          placeholder={NEW_AGENT_PLACEHOLDER}
          onChange={(e) => setText(e.target.value)}
          onKeyDown={(e) => {
            if (e.key === "Enter" && !e.shiftKey && !e.nativeEvent.isComposing) {
              e.preventDefault();
              void send();
            }
          }}
          className="block min-h-24 w-full resize-none bg-transparent px-2.5 pt-2.5 pb-2 text-[16.5px] leading-[1.45] tracking-[-0.015em] text-text outline-none placeholder:text-ink-3 md:text-[18px]"
        />
        <div className="flex items-center justify-end gap-3">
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

      {/* no templates (none yet, or the list failed): no empty section */}
      {templates.length ? (
        <section aria-labelledby="tpl-h" className="mt-[52px]">
          <div className="mb-3.5 flex flex-wrap items-baseline justify-between gap-2">
            <h2 id="tpl-h" className="text-[17px] font-bold tracking-tight text-text">
              Start from a template
            </h2>
            <span className="text-[13px] text-ink-3">It goes in the box above, so you can change it first</span>
          </div>
          <div className="grid grid-cols-1 gap-3.5 sm:grid-cols-2 min-[1120px]:grid-cols-4">
            {templates.map((t) => {
              const Icon = ICONS[t.icon];
              return (
                <button
                  key={t.id}
                  type="button"
                  onClick={() => pick(t.prompt)}
                  className="flex flex-col gap-3.5 rounded-card border border-border bg-surface p-[18px] text-left transition-[transform,box-shadow] duration-300 hover:-translate-y-0.5 hover:shadow-[var(--shadow-float-value)] focus-visible:ring-2 focus-visible:ring-primary focus-visible:outline-none sm:min-h-[200px]"
                >
                  <span className="flex items-center gap-2.5 font-mono text-[12px] font-semibold text-primary-ink">
                    <span className="grid size-[30px] place-items-center rounded-[10px] bg-primary-soft">
                      <Icon className="size-4" aria-hidden="true" />
                    </span>
                    {t.name}
                  </span>
                  <span className="flex-1 text-[14.5px] leading-normal font-medium tracking-[-0.01em] text-pretty text-text">
                    {t.prompt}
                  </span>
                  <small className="font-mono text-[11.5px] text-ink-3">{t.description}</small>
                </button>
              );
            })}
          </div>
        </section>
      ) : null}

      <section aria-labelledby="kinds-h" className="mt-[52px]">
        <div className="mb-3.5 flex flex-wrap items-baseline justify-between gap-2">
          <h2 id="kinds-h" className="text-[17px] font-bold tracking-tight text-text">
            What Zerolag builds
          </h2>
          <span className="text-[13px] text-ink-3">It picks from what you describe, and the plan says which</span>
        </div>
        <div className="grid grid-cols-1 gap-3.5 md:grid-cols-3">
          {KINDS.map((k) => (
            <div
              key={k.title}
              className="grid grid-cols-[44px_minmax(0,1fr)] gap-x-4 gap-y-1 rounded-card border border-border bg-surface p-5"
            >
              <span className="row-span-2 grid size-11 place-items-center rounded-[14px] bg-primary-soft text-primary-ink">
                <k.icon className="size-5" aria-hidden="true" />
              </span>
              <b className="text-[15.5px] tracking-[-0.015em] text-text">{k.title}</b>
              <p className="text-[13.5px] leading-relaxed text-muted">{k.body}</p>
            </div>
          ))}
        </div>
      </section>
    </div>
  );
}

/** `?prompt=` (⌘K's "Make it a job") fills the box; a new one replaces what was there. */
function FromQuery() {
  const prompt = useSearchParams().get("prompt") ?? "";
  return <NewAgent key={prompt} prompt={prompt} />;
}

export default function Page() {
  return (
    <Suspense>
      <FromQuery />
    </Suspense>
  );
}
