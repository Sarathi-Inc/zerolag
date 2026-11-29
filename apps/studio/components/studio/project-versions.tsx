"use client";

import { useEffect, useState } from "react";
import { CloudOff, History } from "lucide-react";
import { listProjectVersions, type PlanVersion } from "@/lib/data";
import { relativeTime } from "@/components/studio/agent-row";
import { EmptyState } from "@/components/studio/empty-state";
import { StatusChip } from "@/components/studio/status-chip";
import { Button } from "@/components/ui/button";
import { Skeleton } from "@/components/ui/skeleton";

/** Plan fields in plain words, as the plan panel names them. */
export const FIELD_LABEL: Record<string, string> = {
  name: "Name",
  job: "Job",
  template: "Template",
  input: "Input",
  output: "Output",
  rules: "Rules",
  outOfScope: "Not doing",
  tone: "Tone",
  examples: "Examples",
  tools: "Tools",
  modelTier: "Model",
  outputFormat: "Output format",
};

export function changedText(v: PlanVersion): string {
  if (v.version === 1 && v.changed.length === 0) return "First plan";
  if (v.changed.length === 0) return "No field changes";
  return `Changed: ${v.changed.map((f) => FIELD_LABEL[f] ?? f).join(", ")}`;
}

/** The newest approved version is the one the agent runs; with none approved, the newest. */
export function currentVersion(versions: PlanVersion[]): number | null {
  return (versions.find((v) => v.approvedAt) ?? versions[0])?.version ?? null;
}

function BuildState({ build }: { build: PlanVersion["build"] }) {
  if (!build) return <span className="text-[13px] text-muted">Not built</span>;
  const cases = `${build.casesPassed} of ${build.casesTotal} tests passed`;
  if (build.status === "building") return <StatusChip status="in_progress" label="Building" />;
  if (build.status === "ready")
    return (
      <span className="flex flex-wrap items-center gap-2">
        <StatusChip status="completed" label="Built" />
        <span className="text-[13px] text-muted">{cases}</span>
      </span>
    );
  return (
    <span className="flex flex-wrap items-center gap-2">
      <StatusChip status="failed" label="Build failed" />
      <span className="text-[13px] text-muted">{cases}</span>
    </span>
  );
}

function VersionItem({ v, current }: { v: PlanVersion; current: boolean }) {
  return (
    <li className="flex flex-wrap items-start gap-x-3 gap-y-3 p-4">
      <span className="flex h-10 min-w-10 shrink-0 items-center justify-center rounded-input bg-primary-soft px-2 font-mono text-[13px] font-medium text-text">
        v{v.version}
      </span>
      <div className="min-w-0 flex-1 basis-56">
        <p className="text-[15px] text-text">
          {changedText(v)}
          {current ? (
            <span className="ml-2 rounded-full bg-surface-muted px-2 py-0.5 align-middle text-xs font-medium text-text">Current</span>
          ) : null}
        </p>
        <p className="text-[13px] text-muted">
          Saved {relativeTime(v.createdAt)} · {v.approvedAt ? `Approved ${relativeTime(v.approvedAt)}` : "Not approved"}
        </p>
      </div>
      <div className="shrink-0 self-center">
        <BuildState build={v.build} />
      </div>
    </li>
  );
}

/** A real agent's plan versions, newest first, each with what changed and its build. */
export function ProjectVersions({ projectId }: { projectId: string }) {
  const [versions, setVersions] = useState<PlanVersion[] | null>(null);
  const [failed, setFailed] = useState(false);
  const [attempt, setAttempt] = useState(0);
  useEffect(() => {
    let live = true;
    listProjectVersions(projectId).then(
      (v) => live && setVersions(v),
      () => live && setFailed(true),
    );
    return () => {
      live = false;
    };
  }, [projectId, attempt]);
  const current = versions ? currentVersion(versions) : null;
  return (
    <section aria-labelledby="ver-h" className="flex flex-col gap-4">
      <div>
        <h2 id="ver-h" className="text-xl font-semibold text-text">
          Versions
        </h2>
        <p className="mt-1 text-[13px] text-muted">Each change to the plan is saved as a new version. The current one is what your agent runs.</p>
      </div>
      {failed ? (
        <EmptyState
          icon={CloudOff}
          title="Can't load the versions"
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
      ) : !versions ? (
        <div aria-busy="true" className="flex flex-col gap-3">
          {[0, 1].map((n) => (
            <Skeleton key={n} className="h-[72px] rounded-card" />
          ))}
        </div>
      ) : versions.length === 0 ? (
        <EmptyState icon={History} title="No versions yet" body="The plan's first version is saved once Zerolag writes it." />
      ) : (
        <ul aria-label="Versions" className="divide-y divide-border rounded-card border border-border bg-surface">
          {versions.map((v) => (
            <VersionItem key={v.version} v={v} current={v.version === current} />
          ))}
        </ul>
      )}
    </section>
  );
}
