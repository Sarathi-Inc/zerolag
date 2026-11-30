"use client";

import { useEffect, useState } from "react";
import { Activity } from "lucide-react";
import { listActivity, type Run } from "@/lib/data";
import { useAgent, useProject } from "@/components/studio/agent-context";
import { ProjectActivity } from "@/components/studio/project-activity";
import { TaskActivity } from "@/components/studio/task-activity";
import { EmptyState } from "@/components/studio/empty-state";
import { RunRow } from "@/components/studio/run-row";
import { Button } from "@/components/ui/button";
import { Skeleton } from "@/components/ui/skeleton";

const FILTERS = [
  { label: "All", match: () => true },
  { label: "Runs", match: (r: Run) => r.kind === "run" },
  { label: "Tools", match: (r: Run) => r.kind === "tool" },
  { label: "Browser", match: (r: Run) => r.kind === "browser" },
  { label: "Schedules", match: (r: Run) => r.kind === "schedule" },
  { label: "Errors", match: (r: Run) => r.kind === "error" || r.status === "failed" },
];

function SamplePage() {
  const { id } = useAgent();
  const [runs, setRuns] = useState<Run[] | null>(null);
  const [filter, setFilter] = useState("All");

  useEffect(() => {
    let live = true;
    listActivity(id).then((x) => live && setRuns(x));
    return () => {
      live = false;
    };
  }, [id]);

  const active = FILTERS.find((f) => f.label === filter) ?? FILTERS[0];
  const shown = runs ? runs.filter(active.match) : [];

  return (
    <section aria-labelledby="act-h" className="flex flex-col gap-4">
      <h2 id="act-h" className="text-xl font-semibold text-text">Activity</h2>
      <div role="group" aria-label="Filter activity" className="flex flex-wrap gap-2">
        {FILTERS.map((f) => (
          <Button
            key={f.label}
            size="sm"
            variant={f.label === filter ? "primary" : "secondary"}
            aria-pressed={f.label === filter}
            onClick={() => setFilter(f.label)}
          >
            {f.label}
          </Button>
        ))}
      </div>
      {!runs ? (
        <div aria-busy="true" className="flex flex-col gap-3">
          {[0, 1, 2].map((n) => <Skeleton key={n} className="h-[72px] rounded-card" />)}
        </div>
      ) : shown.length === 0 ? (
        <EmptyState
          icon={Activity}
          title={runs.length === 0 ? "No activity yet" : `No ${filter.toLowerCase()} to show`}
          body={runs.length === 0 ? "Runs, tool calls and scheduled work appear here once the agent starts working." : "Try another filter."}
        />
      ) : (
        <ul aria-label="Activity" className="divide-y divide-border overflow-hidden rounded-card border border-border bg-surface">
          {shown.map((r) => <RunRow key={r.id} run={r} />)}
        </ul>
      )}
    </section>
  );
}

export default function Page() {
  // a real agent's runs come from its own history; sample agents (UI kit, sweep) keep their fixtures
  const project = useProject();
  if (!project) return <SamplePage />;
  // a long-running agent keeps tasks, not runs; chat and io agents keep their runs list
  return project.draft.prd?.template === "task" ? <TaskActivity projectId={project.draft.id} /> : <ProjectActivity projectId={project.draft.id} />;
}
