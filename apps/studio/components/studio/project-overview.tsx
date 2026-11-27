"use client";

import type { ReactNode } from "react";
import Link from "next/link";
import { Hourglass } from "lucide-react";
import type { AgentTemplate, ProjectAgent } from "@/lib/data";
import { CaseList } from "./build-progress";
import { TIER_LABEL, tierReason } from "./prd-panel";

/** The template in plain words. */
export const TEMPLATE_PLAIN: Record<AgentTemplate, string> = {
  chat: "A chat agent",
  io: "A one-shot tool: input → output",
};

const linkClass =
  "text-[13px] font-medium text-primary-ink hover:underline focus-visible:ring-2 focus-visible:ring-primary focus-visible:outline-none";

function Section({ id, title, action, children }: { id: string; title: string; action?: ReactNode; children: ReactNode }) {
  return (
    <section aria-labelledby={id} className="min-w-0">
      <div className="flex items-center justify-between gap-3">
        <h2 id={id} className="text-xl font-semibold text-text">
          {title}
        </h2>
        {action}
      </div>
      <div className="mt-4">{children}</div>
    </section>
  );
}

function Item({ label, children }: { label: string; children: ReactNode }) {
  return (
    <div className="flex flex-col gap-1">
      <dt className="text-xs font-medium tracking-[0.08em] text-muted uppercase">{label}</dt>
      <dd className="text-[15px] leading-6 text-text">{children}</dd>
    </div>
  );
}

function Bullets({ items }: { items: string[] }) {
  return (
    <ul className="flex list-disc flex-col gap-1 pl-5 marker:text-muted">
      {items.map((i) => (
        <li key={i}>{i}</li>
      ))}
    </ul>
  );
}

/** The latest build's test cases with their stored results. */
export function TestResults({ project }: { project: ProjectAgent }) {
  const { draft, build } = project;
  const conversation = `/agents/new/${draft.id}`;
  if (!build) {
    return (
      <p className="text-[15px] text-muted">
        This agent hasn&apos;t been built yet.{" "}
        <Link href={conversation} className={linkClass}>
          Build it from its conversation
        </Link>
      </p>
    );
  }
  if (build.status === "building") {
    return (
      <p className="text-[15px] text-muted">
        Zerolag is still building this agent.{" "}
        <Link href={conversation} className={linkClass}>
          See the progress
        </Link>
      </p>
    );
  }
  const passed = build.cases.filter((c) => c.passed).length;
  const flaky = build.cases.filter((c) => c.flaky).length;
  return (
    <>
      <p className="mb-4 text-[13px] text-muted">
        {passed} of {build.cases.length} passed
        {flaky ? ` · ${flaky} passed on the second try` : ""}
        {build.status === "build_failed" && build.error ? ` · ${build.error}` : ""}
      </p>
      {build.cases.length ? <CaseList cases={build.cases} /> : null}
    </>
  );
}

/** Overview of an agent Zerolag built: the approved plan in plain words and its test results. */
export function ProjectOverview({ project }: { project: ProjectAgent }) {
  const prd = project.draft.prd;
  return (
    <div className="grid grid-cols-1 gap-10 xl:grid-cols-[minmax(0,3fr)_minmax(0,2fr)]">
      <Section id="about-h" title="About this agent">
        <div className="rounded-card border border-border bg-surface p-5">
          {prd ? (
            <dl className="flex flex-col gap-5">
              <Item label="Job">{prd.job}</Item>
              <Item label="Type">{TEMPLATE_PLAIN[prd.template]}</Item>
              <Item label="Input">{prd.input}</Item>
              <Item label="Output">{prd.output}</Item>
              <Item label="Model">
                <span className="font-medium">{TIER_LABEL[prd.modelTier.tier]}</span>
                <span className="block text-[13px] text-muted">{tierReason(prd)}</span>
              </Item>
              <Item label="Tone">{prd.tone}</Item>
              <Item label="Rules">
                <Bullets items={prd.rules} />
              </Item>
              {prd.outOfScope.length ? (
                <Item label="Not doing">
                  <Bullets items={prd.outOfScope} />
                </Item>
              ) : null}
            </dl>
          ) : (
            <p className="text-[15px] text-muted">This agent has no plan yet.</p>
          )}
        </div>
      </Section>
      <Section
        id="cases-h"
        title="Test cases"
        action={
          <Link href={`/agents/new/${project.draft.id}`} className={linkClass}>
            View build
          </Link>
        }
      >
        <div className="rounded-card border border-border bg-surface p-5">
          <TestResults project={project} />
        </div>
      </Section>
    </div>
  );
}

const NEXT: Record<"test" | "activity" | "deploy" | "versions", { title: string; body: string }> = {
  test: { title: "Test", body: "Soon you'll talk to your agent here, before you deploy it." },
  activity: { title: "Activity", body: "Every run your agent makes will be listed here, with its input and reply." },
  deploy: { title: "Deploy", body: "Deploying your agent, with its API, MCP and A2A endpoints, comes next." },
  versions: { title: "Versions", body: "Each change to the plan will be saved as a version you can go back to." },
};

/** A real agent's tab whose feature lands in the next update of Zerolag. */
export function NextUpdate({ area }: { area: keyof typeof NEXT }) {
  const { title, body } = NEXT[area];
  return (
    <section
      aria-labelledby="next-h"
      className="mx-auto flex w-full max-w-2xl flex-col items-center rounded-card border border-border bg-surface px-6 py-12 text-center"
    >
      <span className="flex size-12 items-center justify-center rounded-card bg-primary-soft text-primary">
        <Hourglass className="size-6" aria-hidden="true" />
      </span>
      <p className="mt-4 text-[13px] font-medium tracking-wide text-muted uppercase">{title}</p>
      <h2 id="next-h" className="mt-1 text-xl font-semibold text-text">
        Arrives in the next update
      </h2>
      <p className="mt-1 max-w-sm text-[15px] text-muted">{body}</p>
    </section>
  );
}
