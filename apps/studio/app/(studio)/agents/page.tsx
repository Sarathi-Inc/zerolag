"use client";

import { useEffect, useState } from "react";
import Link from "next/link";
import { Bot, CloudOff, Plus, Search } from "lucide-react";
import { listProjects, type ProjectSummary } from "@/lib/data";
import { employeeFor, listEmployees, type EmployeeSummary } from "@/lib/employees";
import { PageHeader } from "@/components/studio/page-header";
import { PROJECT_STATUS_LABEL, ProjectRow } from "@/components/studio/agent-row";
import { Button, buttonVariants } from "@/components/ui/button";
import { EmptyState } from "@/components/studio/empty-state";
import { Input } from "@/components/ui/input";
import { Skeleton } from "@/components/ui/skeleton";
import { cn } from "@/lib/utils";

const FILTERS = ["All", "Draft", "Building", "Ready", "Needs attention"] as const;

export default function Page() {
  const [projects, setProjects] = useState<ProjectSummary[] | null>(null);
  const [employees, setEmployees] = useState<EmployeeSummary[]>([]);
  const [failed, setFailed] = useState(false);
  const [attempt, setAttempt] = useState(0);
  const [query, setQuery] = useState("");
  const [filter, setFilter] = useState<(typeof FILTERS)[number]>("All");

  useEffect(() => {
    let live = true;
    listProjects().then(
      (p) => live && setProjects(p),
      () => live && setFailed(true),
    );
    // AI employees get a badge; without the list they still show as agents.
    listEmployees().then(
      (e) => live && setEmployees(e),
      () => {},
    );
    return () => {
      live = false;
    };
  }, [attempt]);

  const shown = projects?.filter(
    (p) =>
      (filter === "All" || PROJECT_STATUS_LABEL[p.status] === filter) &&
      p.title.toLowerCase().includes(query.trim().toLowerCase()),
  );

  return (
    <div className="mx-auto w-full max-w-[1100px] pt-6 md:pt-8">
      <PageHeader
        title="Agents"
        description="Everything you have built or are building."
        actions={
          <Link
            href="/agents/new"
            className="inline-flex h-10 items-center gap-2 rounded-button bg-primary-solid px-4 text-[15px] font-medium text-primary-foreground transition-colors duration-150 hover:bg-primary-solid-hover focus-visible:ring-2 focus-visible:ring-primary focus-visible:ring-offset-2 focus-visible:outline-none"
          >
            <Plus className="size-4" aria-hidden="true" /> New agent
          </Link>
        }
      />
      <div className="mt-6 flex flex-col gap-3 md:flex-row md:items-center md:justify-between">
        <div className="relative md:w-72">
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
        <div role="radiogroup" aria-label="Status" className="flex flex-wrap gap-1.5">
          {FILTERS.map((f) => (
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
                name="status"
                className="absolute inset-0 size-full cursor-pointer opacity-0"
                checked={filter === f}
                onChange={() => setFilter(f)}
              />
              {f}
            </label>
          ))}
        </div>
      </div>
      <div className="mt-6">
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
        ) : !shown ? (
          <Skeleton className="h-40 rounded-card" />
        ) : projects!.length === 0 ? (
          <EmptyState
            icon={Bot}
            title="No agents yet — describe one on Home"
            body="Tell Zerolag what you need in plain English. It asks a few questions, then shows you the plan."
            action={
              <Link href="/home" className={buttonVariants()}>
                Go to Home
              </Link>
            }
          />
        ) : shown.length === 0 ? (
          <EmptyState icon={Bot} title="No agents match" body="Try a different search or filter." />
        ) : (
          <ul aria-label="Agents" className="flex flex-col gap-2">
            {shown.map((p) => (
              <ProjectRow key={p.id} project={p} employee={employeeFor(employees, p.id)} />
            ))}
          </ul>
        )}
      </div>
    </div>
  );
}
