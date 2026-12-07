"use client";

import { Suspense, useEffect, useState } from "react";
import Link from "next/link";
import { useSearchParams } from "next/navigation";
import { BookOpen, Brain, Layers, Plug, type LucideIcon } from "lucide-react";
import { getAgent, listActivity, listVersions, toolWords, type Agent, type Prd, type Run, type Version } from "@/lib/data";
import { useAgent, useEmployee, useProject } from "@/components/studio/agent-context";
import { EmployeeChat } from "@/components/studio/employee/employee-chat";
import { overviewView } from "@/components/studio/agent-tabs";
import { ProjectOverview } from "@/components/studio/project-overview";
import { ProjectGlance } from "@/components/studio/project-glance";
import { CapabilityCard } from "@/components/studio/capability-card";
import { relativeTime } from "@/components/studio/agent-row";
import { StatusChip } from "@/components/studio/status-chip";
import { Skeleton } from "@/components/ui/skeleton";
import { LATER_LEVELS, type LaterArea } from "@/lib/later-levels";

type CardKey = LaterArea | "tools" | "knowledge" | "memory";
const CARDS: { key: CardKey; name: string; icon: LucideIcon }[] = [
  { key: "knowledge", name: "Knowledge", icon: BookOpen },
  { key: "tools", name: "Tools", icon: Plug },
  { key: "skills", name: "Skills", icon: Layers },
  { key: "memory", name: "Memory", icon: Brain },
];

function Section({ id, title, action, children }: { id: string; title: string; action?: React.ReactNode; children: React.ReactNode }) {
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

const linkClass =
  "text-[13px] font-medium text-primary-ink hover:underline focus-visible:ring-2 focus-visible:ring-primary focus-visible:outline-none";

function RecentActivity({ runs }: { runs: Run[] | null }) {
  if (!runs) return <Skeleton className="h-60 rounded-card" />;
  if (runs.length === 0)
    return (
      <p className="rounded-card border border-border bg-surface p-5 text-[15px] text-muted">
        Nothing has run yet. Test your agent to see activity here.
      </p>
    );
  return (
    <ul aria-label="Recent activity" className="divide-y divide-border overflow-hidden rounded-card border border-border bg-surface">
      {runs.slice(0, 5).map((r) => (
        <li key={r.id} className="flex items-center gap-3 px-4 py-3">
          <span className="min-w-0 flex-1">
            <span className="block truncate text-[15px] font-medium text-text">{r.title}</span>
            <span className="block truncate text-[13px] text-muted">
              {r.detail} · {relativeTime(r.at)}
            </span>
          </span>
          <StatusChip status={r.status} className="shrink-0" />
        </li>
      ))}
    </ul>
  );
}

function VersionCard({ agent, versions }: { agent: Agent; versions: Version[] | null }) {
  if (!versions) return <Skeleton className="h-32 rounded-card" />;
  const current = versions.find((v) => v.current) ?? versions[0];
  return (
    <div className="rounded-card border border-border bg-surface p-5">
      {current ? (
        <>
          <div className="flex items-center gap-2">
            <span className="rounded-full bg-primary-soft px-2.5 py-0.5 text-xs font-medium text-primary-ink">
              {current.id}
            </span>
            <span className="text-[13px] text-muted">Current version</span>
          </div>
          <p className="mt-3 text-[15px] text-text">{current.summary}</p>
          <p className="mt-1 text-[13px] text-muted">
            {current.author} · {relativeTime(current.createdAt)}
          </p>
        </>
      ) : (
        <p className="text-[15px] text-muted">No versions yet. Updated {relativeTime(agent.updatedAt)}.</p>
      )}
      <Link href={`/agents/${agent.id}/versions`} className={`${linkClass} mt-4 inline-block`}>
        View versions
      </Link>
    </div>
  );
}

function SampleOverview() {
  const base = useAgent();
  const [agent, setAgent] = useState<Agent>(base);
  const [runs, setRuns] = useState<Run[] | null>(null);
  const [versions, setVersions] = useState<Version[] | null>(null);

  useEffect(() => {
    let live = true;
    // The layout stays mounted between tabs, so re-read the agent for fresh capability counts.
    getAgent(base.id).then((a) => live && a && setAgent(a));
    listActivity(agent.id).then((r) => live && setRuns(r));
    listVersions(agent.id).then((v) => live && setVersions(v));
    return () => {
      live = false;
    };
  }, [agent.id, base.id]);

  return (
    <div className="flex flex-col gap-10">
      <Capabilities agentId={agent.id} />
      <div className="grid grid-cols-1 gap-10 xl:grid-cols-[minmax(0,2fr)_minmax(0,1fr)]">
        <Section
          id="act-h"
          title="Recent activity"
          action={
            <Link href={`/agents/${agent.id}/activity`} className={linkClass}>
              View all
            </Link>
          }
        >
          <RecentActivity runs={runs} />
        </Section>
        <Section id="ver-h" title="Version">
          <VersionCard agent={agent} versions={versions} />
        </Section>
      </div>
    </div>
  );
}

/** The Tools card is live: the plan's tools in plain words. */
function toolsSummary(tools: Prd["tools"] | undefined): string {
  const words = toolWords(tools);
  return words.length ? words.join(", ") : "No tools";
}

/** The Knowledge card is live too (Level 4): whether the agent answers from documents. */
function knowledgeSummary(tools: Prd["tools"] | undefined): string {
  return tools?.includes("knowledge_search") ? "Answers from its documents" : "Add documents in its Knowledge tab";
}

/** The Memory card is live too (Level 6): whether a chat agent remembers its users. */
function memorySummary(memory: Prd["memory"] | undefined): string {
  return memory ? "Remembers its users" : "Doesn't remember its users";
}

function summaryFor(key: CardKey, tools: Prd["tools"] | undefined, memory: Prd["memory"] | undefined): string {
  if (key === "tools") return toolsSummary(tools);
  if (key === "knowledge") return knowledgeSummary(tools);
  if (key === "memory") return memorySummary(memory);
  return `Arrives in ${LATER_LEVELS[key].level}`;
}

function Capabilities({ agentId, tools, memory }: { agentId: string; tools?: Prd["tools"]; memory?: Prd["memory"] }) {
  return (
    <Section id="cap-h" title="Agent capabilities">
      <div className="grid grid-cols-1 gap-4 md:grid-cols-2 xl:grid-cols-3">
        {CARDS.map((c) => (
          <CapabilityCard
            key={c.key}
            href={`/agents/${agentId}/${c.key}`}
            icon={c.icon}
            name={c.name}
            summary={summaryFor(c.key, tools, memory)}
            later={c.key === "skills"}
          />
        ))}
      </div>
    </Section>
  );
}

/** An AI employee's default view is its chat (a run's link names the thread and time). */
function EmployeeOverview() {
  const project = useProject()!;
  const employee = useEmployee()!;
  const params = useSearchParams();
  return <EmployeeChat projectId={project.draft.id} employee={employee} thread={params.get("thread")} at={params.get("at")} />;
}

export default function Page() {
  const project = useProject();
  const employee = useEmployee();
  const view = overviewView(!!project, !!employee);
  if (view === "chat")
    return (
      <Suspense>
        <EmployeeOverview />
      </Suspense>
    );
  if (view === "sample" || !project) return <SampleOverview />;
  return (
    <div className="flex flex-col gap-10">
      <ProjectOverview project={project} />
      <ProjectGlance projectId={project.draft.id} />
      <Capabilities agentId={project.draft.id} tools={project.draft.prd?.tools} memory={project.draft.prd?.memory} />
    </div>
  );
}
