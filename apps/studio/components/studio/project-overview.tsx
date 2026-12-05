"use client";

import type { ReactNode } from "react";
import Link from "next/link";
import type { AgentTemplate, ProjectAgent } from "@/lib/data";
import { CaseList } from "./build-progress";
import { TIER_LABEL, tierReason } from "./prd-panel";

/** The template in plain words. */
export const TEMPLATE_PLAIN: Record<AgentTemplate, string> = {
  chat: "A chat agent",
  io: "A one-shot tool: input → output",
  task: "A long-running agent: works on a task and tells you when it is done",
  employee: "An AI employee: works on its own in your apps and asks before it acts",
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
  // document checks waiting for documents ran nowhere: neither passed nor failed
  const ran = build.cases.filter((c) => !c.needs_documents);
  const passed = ran.filter((c) => c.passed).length;
  const flaky = ran.filter((c) => c.flaky).length;
  const waiting = build.cases.length - ran.length;
  return (
    <>
      <p className="mb-4 text-[13px] text-muted">
        {passed} of {ran.length} passed
        {waiting ? ` · ${waiting} waiting for documents` : ""}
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
