"use client";

import { useEffect, useState, type ReactNode } from "react";
import Link from "next/link";
import { Bot, CloudOff, Plus, Search } from "lucide-react";
import { listProjects, listSharedProjects, type ProjectSummary, type SharedProject } from "@/lib/data";
import { lastOpened, listEmployees, type EmployeeSummary } from "@/lib/employees";
import { ROSTER_FILTERS, buildRoster, filterRoster, rosterSize, type RosterFilter } from "@/lib/roster";
import { DeployedRosterRow, EmployeeRosterRow, InProgressRow, RosterHead, SharedRosterRow } from "@/components/studio/agent-row";
import { Button, buttonVariants } from "@/components/ui/button";
import { EmptyState } from "@/components/studio/empty-state";
import { Input } from "@/components/ui/input";
import { Skeleton } from "@/components/ui/skeleton";
import { cn } from "@/lib/utils";

function Section({
  id,
  title,
  note,
  head,
  quiet,
  children,
}: {
  id: string;
  title: string;
  note: string;
  head?: string;
  quiet?: boolean;
  children: ReactNode;
}) {
  return (
    <section aria-labelledby={id} className="mt-8 first:mt-0">
      <div className="mb-3.5 flex flex-wrap items-baseline justify-between gap-2">
        <h2 id={id} className={cn("text-[17px] font-bold tracking-tight", quiet ? "text-muted" : "text-text")}>
          {title}
        </h2>
        <span className="text-[13px] text-ink-3">{note}</span>
      </div>
      <div className={cn("overflow-hidden rounded-card border border-border", quiet ? "bg-transparent" : "bg-surface")}>
        {head ? <RosterHead second={head} /> : null}
        <ul aria-labelledby={id} className="divide-y divide-border">
          {children}
        </ul>
      </div>
    </section>
  );
}

export default function Page() {
  const [projects, setProjects] = useState<ProjectSummary[] | null>(null);
  const [employees, setEmployees] = useState<EmployeeSummary[]>([]);
  const [shared, setShared] = useState<SharedProject[]>([]);
  const [opened, setOpened] = useState<Record<string, string>>({});
  const [failed, setFailed] = useState(false);
  const [attempt, setAttempt] = useState(0);
  const [query, setQuery] = useState("");
  const [filter, setFilter] = useState<RosterFilter>("All");

  useEffect(() => {
    let live = true;
    listProjects().then(
      (p) => live && setProjects(p),
      () => live && setFailed(true),
    );
    // Agents other people shared with me: without that list, mine still show.
    listSharedProjects().then(
      (s) => live && setShared(s),
      () => {},
    );
    // Without the employees list they still show, as deployed agents or drafts.
    listEmployees().then(
      (e) => {
        if (!live) return;
        setEmployees(e);
        setOpened(lastOpened());
      },
      () => {},
    );
    return () => {
      live = false;
    };
  }, [attempt]);

  const roster = projects ? buildRoster(projects, employees, opened) : null;
  const shown = roster ? filterRoster(roster, filter, query) : null;
  // Shared agents follow the search; a filter other than All is about my own roster.
  const q = query.trim().toLowerCase();
  const sharedShown =
    filter === "All" ? shared.filter((p) => !q || p.title.toLowerCase().includes(q) || p.ownerEmail.toLowerCase().includes(q)) : [];

  return (
    <div className="mx-auto w-full max-w-[1100px] pt-6 pb-16 md:pt-8">
      <header className="flex flex-wrap items-end justify-between gap-4">
        <div>
          <h1 className="text-[30px] leading-[1.08] font-bold tracking-[-0.04em] text-text md:text-[38px]">Agents</h1>
          <p className="mt-2 max-w-[62ch] text-[15.5px] text-pretty text-muted">
            Your AI employees, and the agents you&apos;ve deployed to run on their own.
          </p>
        </div>
        <Link href="/agents/new" className={buttonVariants({ variant: "primary" })}>
          <Plus aria-hidden="true" /> New agent
        </Link>
      </header>
      <div className="mt-6 flex flex-col gap-3 md:flex-row md:items-center md:justify-between">
        <div role="radiogroup" aria-label="Filter agents" className="flex flex-wrap gap-1.5">
          {ROSTER_FILTERS.map((f) => (
            <label
              key={f}
              className={cn(
                "relative inline-flex h-8 cursor-pointer items-center rounded-button border px-3 text-[13px] transition-colors duration-150 has-[:focus-visible]:ring-2 has-[:focus-visible]:ring-primary",
                filter === f
                  ? "border-primary bg-primary-soft font-medium text-text"
                  : "border-border bg-surface text-text hover:bg-surface-muted",
              )}
            >
              <input
                type="radio"
                name="filter"
                className="absolute inset-0 size-full cursor-pointer opacity-0"
                checked={filter === f}
                onChange={() => setFilter(f)}
              />
              {f}
            </label>
          ))}
        </div>
        <div className="relative md:w-64">
          <Search className="pointer-events-none absolute top-1/2 left-3 size-4 -translate-y-1/2 text-muted" aria-hidden="true" />
          <Input
            type="search"
            aria-label="Search agents"
            placeholder="Search agents"
            className="pl-9"
            value={query}
            onChange={(e) => setQuery(e.target.value)}
          />
        </div>
      </div>
      <div className="mt-7">
        {failed ? (
          <EmptyState
            icon={CloudOff}
            title="Can't load your agents"
            body="Check your connection and try again."
            action={
              <Button
                onClick={() => {
                  setFailed(false);
                  setAttempt((n) => n + 1);
                }}
              >
                Retry
              </Button>
            }
          />
        ) : !roster || !shown ? (
          <Skeleton className="h-40 rounded-card" />
        ) : rosterSize(roster) === 0 && shared.length === 0 ? (
          <EmptyState
            icon={Bot}
            title="No agents yet"
            body="Tell Zerolag what you need in plain English. It asks a few questions, then shows you the plan."
            action={
              <Link href="/agents/new" className={buttonVariants()}>
                New agent
              </Link>
            }
          />
        ) : rosterSize(shown) === 0 && sharedShown.length === 0 ? (
          <EmptyState icon={Bot} title="No agents match" body="Try a different search or filter." />
        ) : (
          <>
            {shown.employees.length ? (
              <Section id="ae-h" title="AI employees" note="Work for you inside Zerolag, with your apps" head="Status">
                {shown.employees.map((r) => (
                  <EmployeeRosterRow key={r.project.id} row={r} />
                ))}
              </Section>
            ) : null}
            {shown.deployed.length ? (
              <Section id="ad-h" title="Deployed agents" note="Run on their own, without Zerolag" head="Runs as">
                {shown.deployed.map((p) => (
                  <DeployedRosterRow key={p.id} project={p} />
                ))}
              </Section>
            ) : null}
            {shown.inProgress.length ? (
              <Section id="ip-h" title="In progress" note="Drafts, plans and builds" quiet>
                {shown.inProgress.map((p) => (
                  <InProgressRow key={p.id} project={p} />
                ))}
              </Section>
            ) : null}
            {sharedShown.length ? (
              <Section id="sh-h" title="Shared with me" note="Agents other people invited you to help with">
                {sharedShown.map((p) => (
                  <SharedRosterRow key={p.id} project={p} />
                ))}
              </Section>
            ) : null}
          </>
        )}
      </div>
    </div>
  );
}
