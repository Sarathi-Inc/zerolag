"use client";

import type { ReactNode } from "react";
import Link from "next/link";
import { Circle, CircleAlert, CircleCheck, CircleDashed, CircleX, LoaderCircle, type LucideIcon } from "lucide-react";
import type { Build, BuildCase, BuildStageStatus } from "@/lib/data";
import { Button, buttonVariants } from "@/components/ui/button";
import { StatusChip } from "./status-chip";
import { buildingText } from "./build-text";
import { cn } from "@/lib/utils";

export const READY_TEXT = "Your agent is ready — every test case passed.";
/** Ready, with document checks still waiting for documents (Level 4 knowledge agents). */
export const READY_WAITING_TEXT = "Your agent is ready. Its document checks run once it has documents.";
/** A document check skipped because the agent has no ready documents yet. */
export const NEEDS_DOCUMENTS_TEXT = "Add documents in the Knowledge tab to run this check.";

const STAGE_ICON: Record<BuildStageStatus, { icon: LucideIcon; className: string }> = {
  waiting: { icon: Circle, className: "text-muted" },
  in_progress: { icon: LoaderCircle, className: "text-primary motion-safe:animate-spin" },
  completed: { icon: CircleCheck, className: "text-success" },
  failed: { icon: CircleX, className: "text-danger" },
};

/** The ready card's title: every case passed, or some document checks still wait for documents. */
export function readyText(build: Pick<Build, "cases">): string {
  return build.cases.some((c) => c.needs_documents) ? READY_WAITING_TEXT : READY_TEXT;
}

/** A test case's input as one line: the text, or a conversation's user turns. */
export function caseInputText(input: BuildCase["input"]): string {
  if (typeof input === "string") return input;
  return input
    .filter((m) => m.role === "user")
    .map((m) => m.content)
    .join(" / ");
}

function CaseMark({ c }: { c: BuildCase }) {
  if (c.needs_documents) return <StatusChip status="needs_attention" label="Needs documents" className="shrink-0" />;
  if (!c.passed) return <StatusChip status="failed" label="Failed" className="shrink-0" />;
  if (c.flaky) return <StatusChip status="needs_attention" label="Flaky" className="shrink-0" />;
  return <StatusChip status="completed" label="Passed" className="shrink-0" />;
}

/** Test case results: each case's input, its mark, and why it failed in plain sentences. */
export function CaseList({ cases, className }: { cases: BuildCase[]; className?: string }) {
  return (
    <ul aria-label="Test cases" className={cn("flex flex-col divide-y divide-border", className)}>
      {cases.map((c) => {
        const waiting = !!c.needs_documents;
        const Icon = waiting ? CircleDashed : !c.passed ? CircleX : c.flaky ? CircleDashed : CircleCheck;
        return (
          <li
            key={c.index}
            className="flex gap-3 py-3 first:pt-0 last:pb-0 motion-safe:animate-in motion-safe:fade-in-0 motion-safe:duration-200"
          >
            <Icon
              aria-hidden="true"
              className={cn(
                "mt-0.5 size-4 shrink-0",
                waiting ? "text-muted" : !c.passed ? "text-danger" : c.flaky ? "text-warning" : "text-success",
              )}
            />
            <div className="min-w-0 flex-1">
              <div className="flex items-start justify-between gap-3">
                <p className="min-w-0 text-[15px] break-words text-text">
                  <span className="sr-only">Test case {c.index + 1}: </span>
                  &ldquo;{caseInputText(c.input)}&rdquo;
                </p>
                <CaseMark c={c} />
              </div>
              {waiting ? <p className="mt-0.5 text-[13px] text-muted">{NEEDS_DOCUMENTS_TEXT}</p> : null}
              {c.flaky && !waiting ? <p className="mt-0.5 text-[13px] text-muted">Passed on the second try.</p> : null}
              {!c.passed && c.failures.length ? (
                <ul className="mt-1 flex flex-col gap-0.5 text-[13px] text-muted">
                  {c.failures.map((f, i) => (
                    <li key={i}>{/[.!?]$/.test(f) ? f : `${f}.`}</li>
                  ))}
                </ul>
              ) : null}
            </div>
          </li>
        );
      })}
    </ul>
  );
}

function Shell({ children }: { children: ReactNode }) {
  return (
    <section
      aria-label="Build"
      className="rounded-card border border-border bg-surface p-4 motion-safe:animate-in motion-safe:fade-in-0 motion-safe:duration-200 sm:p-5"
    >
      {children}
    </section>
  );
}

function Title({ icon: Icon, tone, title, body }: { icon: LucideIcon; tone: string; title: string; body?: string }) {
  return (
    <div role="status" className="flex items-start gap-3">
      <Icon className={cn("mt-0.5 size-5 shrink-0", tone)} aria-hidden="true" />
      <div className="min-w-0">
        <h2 className="text-[15px] font-semibold text-text">{title}</h2>
        {body ? <p className="mt-0.5 text-[13px] text-muted">{body}</p> : null}
      </div>
    </div>
  );
}

function Actions({ children }: { children: ReactNode }) {
  return (
    <div className="mt-4 flex flex-col gap-2 border-t border-border pt-4 sm:flex-row">
      {children}
      <Link href="/agents" className={cn(buttonVariants({ variant: "secondary" }), "w-full sm:w-fit")}>
        Back to Agents
      </Link>
    </div>
  );
}

/**
 * The approved plan's build, as the server reports it: live stages and case results while
 * building, then Ready (open the agent) or a calm Needs-attention card with Try again.
 * Never shows percentages.
 */
export function BuildProgress({
  projectId,
  build,
  onRetry,
  retrying,
  starting = false,
}: {
  projectId: string;
  /** the build was just started and its first progress hasn't arrived yet */
  starting?: boolean;
  /** null for a plan approved before builds existed */
  build: Build | null;
  onRetry: () => void;
  retrying: boolean;
}) {
  if (!build && starting) {
    return (
      <Shell>
        <Title
          icon={LoaderCircle}
          tone="text-primary motion-safe:animate-spin"
          title="Starting the build…"
          body="I'll show each step as it happens."
        />
      </Shell>
    );
  }

  if (!build) {
    return (
      <Shell>
        <Title
          icon={CircleCheck}
          tone="text-success"
          title="Plan approved"
          body="This plan hasn't been built yet. Zerolag writes the agent, then checks it against every example."
        />
        <Actions>
          <Button className="w-full sm:w-fit" onClick={onRetry} disabled={retrying}>
            Build the agent
          </Button>
        </Actions>
      </Shell>
    );
  }

  if (build.status === "ready") {
    return (
      <Shell>
        <Title icon={CircleCheck} tone="text-success" title={readyText(build)} />
        {build.cases.length ? <CaseList cases={build.cases} className="mt-4 border-t border-border pt-4" /> : null}
        <Actions>
          <Link href={`/agents/${projectId}`} className={cn(buttonVariants(), "w-full sm:w-fit")}>
            Open agent
          </Link>
        </Actions>
      </Shell>
    );
  }

  if (build.status === "build_failed") {
    const failing = build.cases.filter((c) => !c.passed && !c.needs_documents);
    const checks = build.checks ?? [];
    return (
      <Shell>
        <Title
          icon={CircleAlert}
          tone="text-warning"
          title="Your agent needs attention"
          body={build.error ?? "The build didn't finish."}
        />
        {checks.length ? (
          <div className="mt-4 border-t border-border pt-4">
            <p className="mb-2 text-[13px] text-muted">
              {checks.length === 1 ? "This check didn't pass:" : `These ${checks.length} checks didn't pass:`}
            </p>
            <ul aria-label="Checks that didn't pass" className="flex flex-col gap-2">
              {checks.map((c, i) => (
                <li key={i} className="flex gap-3 text-[15px] break-words text-text">
                  <CircleX aria-hidden="true" className="mt-0.5 size-4 shrink-0 text-danger" />
                  <span className="min-w-0">{/[.!?]$/.test(c) ? c : `${c}.`}</span>
                </li>
              ))}
            </ul>
          </div>
        ) : null}
        {failing.length ? (
          <div className="mt-4 border-t border-border pt-4">
            <p className="mb-3 text-[13px] text-muted">
              {failing.length === 1 ? "This test case still fails:" : `These ${failing.length} test cases still fail:`}
            </p>
            <CaseList cases={failing} />
          </div>
        ) : null}
        <p className="mt-4 text-[13px] text-muted">Try again to build it from the same plan.</p>
        <Actions>
          <Button className="w-full sm:w-fit" onClick={onRetry} disabled={retrying}>
            Try again
          </Button>
        </Actions>
      </Shell>
    );
  }

  return (
    <Shell>
      <Title
        icon={LoaderCircle}
        tone="text-primary motion-safe:animate-spin"
        title="Building your agent"
        body={buildingText(build)}
      />
      <ol aria-label="Build stages" className="mt-4 flex flex-col gap-0.5 border-t border-border pt-3">
        {build.stages.map((s) => {
          const { icon: Icon, className } = STAGE_ICON[s.status];
          return (
            <li key={s.name} className="flex items-center gap-3 rounded-input py-2">
              <Icon className={cn("size-4 shrink-0", className)} aria-hidden="true" />
              <span className={cn("min-w-0 flex-1 text-[15px]", s.status === "waiting" ? "text-muted" : "text-text")}>
                {s.name}
              </span>
              <StatusChip status={s.status} className="shrink-0" />
            </li>
          );
        })}
      </ol>
      {build.cases.length ? (
        <div className="mt-3 border-t border-border pt-4">
          <CaseList cases={build.cases} />
        </div>
      ) : null}
    </Shell>
  );
}
