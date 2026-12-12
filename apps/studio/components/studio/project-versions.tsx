"use client";

import { useEffect, useState } from "react";
import { ApiError, errorMessage } from "@/lib/api";
import { getBuild, rebuildOnLatestTemplate, type Build } from "@/lib/data";
import { BuildProgress } from "@/components/studio/build-progress";
import { needsTemplateRebuild } from "@/components/studio/build-text";
import { Button } from "@/components/ui/button";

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

const POLL_MS = 1500;

/**
 * In Setup: offered when the agent's build used an older template than the latest. Starts the rebuild,
 * shows the server's warning, and follows the build with the usual progress card.
 */
export function TemplateRebuild({ projectId, onDone }: { projectId: string; onDone: () => void }) {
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
