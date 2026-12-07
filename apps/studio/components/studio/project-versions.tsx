"use client";

import { useEffect, useState } from "react";
import { CloudOff, History } from "lucide-react";
import { ApiError, errorMessage } from "@/lib/api";
import { getBuild, listProjectVersions, rebuildOnLatestTemplate, type Build, type PlanVersion } from "@/lib/data";
import { BuildProgress } from "@/components/studio/build-progress";
import { needsTemplateRebuild } from "@/components/studio/build-text";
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
  knowledge: "Knowledge",
  memory: "Memory",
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

const POLL_MS = 1500;

/**
 * Offered when the agent's build used an older template than the latest. Starts the rebuild,
 * shows the server's warning, and follows the build with the usual progress card.
 */
function TemplateRebuild({ projectId, onDone }: { projectId: string; onDone: () => void }) {
  const [build, setBuild] = useState<Build | null>(null);
  const [starting, setStarting] = useState(false);
  const [following, setFollowing] = useState(false);
  const [started, setStarted] = useState(false);
  const [warning, setWarning] = useState<string | null>(null);
  const [error, setError] = useState<string | null>(null);
  const [attempt] = useState(0);

  useEffect(() => {
    let live = true;
    getBuild(projectId).then(
      (b) => live && setBuild(b),
      () => {},
    );
    return () => {
      live = false;
    };
  }, [projectId, attempt]);

  useEffect(() => {
    if (!following) return;
    let live = true;
    let timer: ReturnType<typeof setTimeout>;
    const tick = async () => {
      try {
        const next = await getBuild(projectId);
        if (!live) return;
        setBuild(next);
        if (next.status !== "building") {
          setFollowing(false);
          if (next.status === "ready") {
            setWarning(null);
            onDone();
          }
          return;
        }
      } catch (e) {
        if (e instanceof ApiError && e.status === 401) return;
      }
      if (live) timer = setTimeout(tick, POLL_MS);
    };
    timer = setTimeout(tick, POLL_MS);
    return () => {
      live = false;
      clearTimeout(timer);
    };
  }, [following, projectId, onDone]);

  async function start() {
    setStarting(true);
    setError(null);
    try {
      const res = await rebuildOnLatestTemplate(projectId);
      setWarning(res.warning ?? null);
      setBuild(res.build);
      setStarted(true);
      setFollowing(true);
    } catch (e) {
      setError(errorMessage(e, "Couldn't start the rebuild. Try again."));
    } finally {
      setStarting(false);
    }
  }

  const inProgress = following || build?.status === "building";
  const failedNow = started && build?.status === "build_failed";
  if (!inProgress && !failedNow && !needsTemplateRebuild(build)) return null;
  return (
    <div className="flex flex-col gap-3 rounded-card border border-border bg-surface p-4">
      {inProgress || failedNow ? (
        <BuildProgress projectId={projectId} build={build} onRetry={start} retrying={starting} />
      ) : (
        <div className="flex flex-wrap items-center gap-3">
          <div className="min-w-0 flex-1 basis-56">
            <p className="text-[15px] font-medium text-text">A newer template is available</p>
            <p className="text-[13px] text-muted">
              Built on template {build?.templateVersion}. The latest is {build?.latestTemplateVersion}.
            </p>
          </div>
          <Button onClick={start} disabled={starting}>
            Rebuild on the latest template
          </Button>
        </div>
      )}
      {warning ? (
        <p role="status" className="text-[13px] text-muted">
          {warning}
        </p>
      ) : null}
      {error ? (
        <p role="alert" className="text-[13px] text-danger">
          {error}
        </p>
      ) : null}
    </div>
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
      {!failed && versions ? <TemplateRebuild projectId={projectId} onDone={() => setAttempt((n) => n + 1)} /> : null}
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
