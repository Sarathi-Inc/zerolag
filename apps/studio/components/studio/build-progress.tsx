"use client";

import { useEffect, useState } from "react";
import Link from "next/link";
import { Circle, CircleAlert, CircleCheck, CircleX, FlaskConical, LoaderCircle, type LucideIcon } from "lucide-react";
import { finishDraft, getBuild, type BuildStage, type StageStatus } from "@/lib/data";
import { buttonVariants } from "@/components/ui/button";
import { StatusChip } from "./status-chip";
import { cn } from "@/lib/utils";

const POLL_MS = 250;

const ICON: Record<StageStatus, { icon: LucideIcon; className: string }> = {
  waiting: { icon: Circle, className: "text-muted" },
  in_progress: { icon: LoaderCircle, className: "text-primary motion-safe:animate-spin" },
  completed: { icon: CircleCheck, className: "text-success" },
  needs_attention: { icon: CircleAlert, className: "text-warning" },
  failed: { icon: CircleX, className: "text-danger" },
};

/** The build stages for an approved plan. Polls the build; never shows percentages. */
export function BuildProgress({ draftId, onReady }: { draftId: string; onReady?: (agentId: string) => void }) {
  const [stages, setStages] = useState<BuildStage[] | null>(null);
  const [agentId, setAgentId] = useState<string | null>(null);

  useEffect(() => {
    let live = true;
    let timer: ReturnType<typeof setTimeout> | undefined;
    async function poll() {
      const next = await getBuild(draftId);
      if (!live) return;
      setStages(next);
      if (next.every((s) => s.status === "completed")) {
        const id = await finishDraft(draftId);
        if (!live || !id) return;
        setAgentId(id);
        onReady?.(id);
        return;
      }
      timer = setTimeout(poll, POLL_MS);
    }
    poll();
    return () => {
      live = false;
      clearTimeout(timer);
    };
    // onReady is a notification only; re-polling when it changes is not wanted
    // eslint-disable-next-line react-hooks/exhaustive-deps
  }, [draftId]);

  return (
    <section
      aria-labelledby="build-title"
      className="rounded-card border border-border bg-surface p-4 motion-safe:animate-in motion-safe:fade-in-0 motion-safe:duration-200 sm:p-5"
    >
      <div role="status" aria-live="polite">
        <h2 id="build-title" className="text-[15px] font-semibold text-text">
          {agentId ? "Your agent is ready to test" : "Building your agent"}
        </h2>
        <p className="mt-0.5 text-[13px] text-muted">
          {agentId
            ? "Every stage finished. Open it to look around, or try it in the test playground."
            : "I'll show each stage as it finishes."}
        </p>
      </div>
      <ol aria-label="Build stages" className="mt-4 flex flex-col gap-1">
        {(stages ?? []).map((s) => {
          const { icon: Icon, className } = ICON[s.status];
          return (
            <li key={s.id} className="flex items-center gap-3 rounded-input px-1 py-2">
              <Icon className={cn("size-4 shrink-0", className)} aria-hidden="true" />
              <span className={cn("flex-1 text-[15px]", s.status === "waiting" ? "text-muted" : "text-text")}>
                {s.label}
              </span>
              <StatusChip status={s.status} />
            </li>
          );
        })}
      </ol>
      {agentId ? (
        <div className="mt-4 flex flex-col gap-2 border-t border-border pt-4 sm:flex-row">
          <Link href={`/agents/${agentId}`} className={cn(buttonVariants({ variant: "primary" }))}>
            Open agent
          </Link>
          <Link href={`/agents/${agentId}/test`} className={cn(buttonVariants({ variant: "secondary" }))}>
            <FlaskConical aria-hidden="true" />
            Test it
          </Link>
        </div>
      ) : null}
    </section>
  );
}
