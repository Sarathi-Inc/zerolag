"use client";

import { Suspense, useEffect, useRef, useState } from "react";
import Link from "next/link";
import { useRouter, useSearchParams } from "next/navigation";
import { ArrowRight } from "lucide-react";
import { toast } from "sonner";
import { errorMessage } from "@/lib/api";
import { listProjects, listTemplates, startDraft, type ProjectSummary, type Template } from "@/lib/data";
import { Composer } from "@/components/studio/composer";
import { TemplateCard } from "@/components/studio/template-card";
import { ProjectRow } from "@/components/studio/agent-row";
import { startThread, threadHref } from "@/lib/assistant";
import { Skeleton } from "@/components/ui/skeleton";

/** Thin line motif, Home only. Colour from currentColor, never above 6% opacity. */
function LineMotif() {
  return (
    <svg
      viewBox="0 0 400 320"
      fill="none"
      aria-hidden="true"
      className="pointer-events-none absolute top-0 right-0 hidden h-full w-[420px] text-primary opacity-[0.06] lg:block"
    >
      {Array.from({ length: 18 }, (_, i) => (
        <path
          key={i}
          d={`M0 ${40 + i * 10} C 90 ${-10 + i * 12}, 170 ${260 - i * 6}, 260 ${140 + i * 5} S 370 ${20 + i * 8}, 400 ${60 + i * 6}`}
          stroke="currentColor"
          strokeWidth="1"
        />
      ))}
    </svg>
  );
}

function HomeContent() {
  const router = useRouter();
  const params = useSearchParams();
  const urlPrompt = params.get("prompt") ?? "";
  const [picked, setPicked] = useState<{ text: string; n: number; base: string } | null>(null);
  const live = picked && picked.base === urlPrompt ? picked : null;
  const seed = { text: live?.text ?? urlPrompt, key: `${urlPrompt}|${live?.n ?? 0}` };
  const [templates, setTemplates] = useState<Template[] | null>(null);
  const [agents, setAgents] = useState<ProjectSummary[] | null>(null);
  const [agentsFailed, setAgentsFailed] = useState(false);

  useEffect(() => {
    listTemplates().then((t) => setTemplates(t.slice(0, 4)));
  }, []);
  useEffect(() => {
    let live = true;
    listProjects().then(
      (a) => live && setAgents(a.slice(0, 4)),
      () => live && setAgentsFailed(true),
    );
    return () => {
      live = false;
    };
  }, []);

  const starting = useRef(false);
  async function start(text: string) {
    if (starting.current) return;
    starting.current = true;
    try {
      const id = await startDraft(text);
      router.push(`/agents/new/${id}`);
    } catch (e) {
      starting.current = false;
      toast(errorMessage(e, "Couldn't start that — try again."));
      return false;
    }
  }

  async function ask(text: string) {
    try {
      const r = await startThread(text);
      router.push(threadHref(r.thread_id));
    } catch (e) {
      toast(errorMessage(e, "Couldn't start that — try again."));
      return false;
    }
  }

  return (
    <div className="mx-auto w-full max-w-[1100px] pt-6 pb-8 md:pt-12">
      <section className="relative">
        <LineMotif />
        <div className="relative max-w-[760px]">
          <p className="text-xs font-medium tracking-[0.14em] text-muted">AI EMPLOYEE BUILDER</p>
          <h1 className="mt-4 text-[32px] leading-[1.1] font-semibold tracking-tight text-text md:text-4xl lg:text-[44px] text-balance max-w-[640px]">
            <span data-testid="h1-first">Build</span> intelligent employees <span data-testid="h1-for">for</span> your
            business
          </h1>
          <p className="mt-4 max-w-[560px] text-[15px] text-muted">
            Describe what you need in plain English. I&apos;ll design, build, and deploy a production-ready AI employee
            for you.
          </p>
          <Composer
            key={seed.key}
            className="mt-8"
            placeholder="What would you like to build?"
            chips
            initialValue={seed.text}
            autoFocus={!!seed.text}
            onSubmit={start}
          />
        </div>
      </section>

      <section className="mt-12 max-w-[760px]" aria-labelledby="ask-h">
        <h2 id="ask-h" className="text-xl font-semibold text-text">
          Or ask for something to be done now
        </h2>
        <p className="mt-1 text-[15px] text-muted">
          Your assistant can use your apps, the web and a browser, and suggest an AI employee when a task should repeat.
        </p>
        <Composer className="mt-4" placeholder="What should I do for you?" onSubmit={ask} />
      </section>

      <section className="mt-12" aria-labelledby="tpl-h">
        <div className="flex items-center justify-between">
          <h2 id="tpl-h" className="text-xl font-semibold text-text">
            Get started with a template
          </h2>
          <Link
            href="/templates"
            className="inline-flex items-center gap-1 text-[13px] font-medium text-primary-ink hover:underline focus-visible:ring-2 focus-visible:ring-primary focus-visible:outline-none"
          >
            View all <ArrowRight className="size-3.5" aria-hidden="true" />
          </Link>
        </div>
        <div className="mt-4 grid grid-cols-1 gap-3 sm:grid-cols-2 lg:grid-cols-4">
          {templates
            ? templates.map((t) => (
                <TemplateCard key={t.id} template={t} onSelect={(tpl) => setPicked((p) => ({ text: tpl.prompt, n: (p?.n ?? 0) + 1, base: urlPrompt }))} />
              ))
            : Array.from({ length: 4 }, (_, i) => <Skeleton key={i} className="h-[120px] rounded-card" />)}
        </div>
      </section>

      <section className="mt-12" aria-labelledby="recent-h">
        <h2 id="recent-h" className="text-xl font-semibold text-text">
          Recent agents
        </h2>
        {agentsFailed ? (
          <p className="mt-4 text-[15px] text-muted">Your agents couldn&apos;t load. Refresh to try again.</p>
        ) : agents && agents.length === 0 ? (
          <p className="mt-4 rounded-card border border-dashed border-border bg-surface px-4 py-5 text-[15px] text-muted">
            No agents yet — describe one above.
          </p>
        ) : (
          <ul aria-labelledby="recent-h" className="mt-4 flex flex-col gap-2">
            {agents
              ? agents.map((p) => <ProjectRow key={p.id} project={p} />)
              : Array.from({ length: 3 }, (_, i) => (
                  <li key={i}>
                    <Skeleton className="h-[62px] rounded-card" />
                  </li>
                ))}
          </ul>
        )}
      </section>
    </div>
  );
}

export default function Page() {
  return (
    <Suspense>
      <HomeContent />
    </Suspense>
  );
}
