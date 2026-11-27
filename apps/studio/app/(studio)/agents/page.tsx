"use client";

import { useEffect, useState } from "react";
import Link from "next/link";
import { Bot, Plus, Search } from "lucide-react";
import { listAgents, type Agent } from "@/lib/data";
import { useStudio } from "@/lib/store";
import { PageHeader } from "@/components/studio/page-header";
import { AgentRow } from "@/components/studio/agent-row";
import { EmptyState } from "@/components/studio/empty-state";
import { Input } from "@/components/ui/input";
import { Skeleton } from "@/components/ui/skeleton";
import { cn } from "@/lib/utils";

const FILTERS: { label: string; status: Agent["status"] | null }[] = [
  { label: "All", status: null },
  { label: "Active", status: "active" },
  { label: "Draft", status: "draft" },
  { label: "Needs attention", status: "needs_attention" },
  { label: "Paused", status: "paused" },
];

export default function Page() {
  const [agents, setAgents] = useState<Agent[] | null>(null);
  const [query, setQuery] = useState("");
  const [filter, setFilter] = useState("All");
  const storeAgents = useStudio((s) => s.agents);

  useEffect(() => {
    let live = true;
    listAgents().then((a) => live && setAgents(a));
    return () => {
      live = false;
    };
  }, [storeAgents]);

  const status = FILTERS.find((f) => f.label === filter)?.status ?? null;
  const shown = agents?.filter(
    (a) => (!status || a.status === status) && a.name.toLowerCase().includes(query.trim().toLowerCase()),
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
              key={f.label}
              className={cn(
                "relative inline-flex h-8 cursor-pointer items-center rounded-button border px-3 text-[13px] transition-colors duration-150 has-[:focus-visible]:ring-2 has-[:focus-visible]:ring-primary",
                filter === f.label
                  ? "border-primary bg-primary-soft font-medium text-text"
                  : "border-border bg-surface text-text hover:bg-surface-muted",
              )}
            >
              <input
                type="radio"
                name="status"
                className="absolute inset-0 size-full cursor-pointer opacity-0"
                checked={filter === f.label}
                onChange={() => setFilter(f.label)}
              />
              {f.label}
            </label>
          ))}
        </div>
      </div>
      <div className="mt-6">
        {!shown ? (
          <Skeleton className="h-40 rounded-card" />
        ) : shown.length === 0 ? (
          <EmptyState icon={Bot} title="No agents match" body="Try a different search or filter." />
        ) : (
          <ul aria-label="Agents" className="flex flex-col gap-2">
            {shown.map((a) => (
              <AgentRow key={a.id} agent={a} />
            ))}
          </ul>
        )}
      </div>
    </div>
  );
}
