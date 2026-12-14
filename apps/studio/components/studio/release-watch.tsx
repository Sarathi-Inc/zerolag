"use client";

import { useState } from "react";
import { Eye, PauseCircle } from "lucide-react";
import { revertToVersion, type ReleaseWatch } from "@/lib/data";
import { ConfirmDialog } from "@/components/studio/confirm-dialog";
import { Button } from "@/components/ui/button";

export const PAUSED_AFTER_ROLLBACKS = "Self-improvement is paused for this agent after two rollbacks in 14 days.";

/** What the watch is doing now, in one sentence. */
export function watchText(w: ReleaseWatch): string {
  const p = w.previous ?? w.version - 1;
  if (w.stage === "shadow")
    return `v${w.version} is trying the next ${w.shadow.of} jobs alongside v${p}: ${w.shadow.done} of ${w.shadow.of} done. Nothing it does reaches outside.`;
  if (w.stage === "canary") return `v${w.version} is taking the next ${w.canary.of} jobs: ${w.canary.done} of ${w.canary.of} done.`;
  const runs = `Watching v${w.version} on real runs: ${Math.min(w.runs, w.runsNeeded)} of ${w.runsNeeded}.`;
  return w.kind === "owner"
    ? `${runs} Zerolag will tell you if things get worse.`
    : `${runs} It goes back to v${p} by itself if things get worse.`;
}

/** Undo is for the agent's own release once it is live (not the owner's change, not while it
 *  only tries jobs alongside). */
export const canUndo = (w: ReleaseWatch) => w.kind === "rules" && w.stage !== "shadow" && w.previous != null;

export const undoQuestion = (p: number) => `Go back to v${p}? Automatic releases start over.`;

/** Undo: the same revert as Go back, to the version before the watched one. */
export async function undoRelease(projectId: string, w: ReleaseWatch) {
  if (w.previous == null) return;
  return revertToVersion(projectId, w.previous);
}

export interface ReleaseWatchViewProps {
  watch: ReleaseWatch | null;
  /** paused after two rollbacks in 14 days */
  paused: boolean;
  busy: boolean;
  onUndo: () => void;
  onResume: () => void;
}

/** The release being watched (with Undo on the agent's own), and the pause after rollbacks. */
export function ReleaseWatchView({ watch, paused, busy, onUndo, onResume }: ReleaseWatchViewProps) {
  if (!watch && !paused) return null;
  return (
    <div className="flex flex-col gap-3">
      {paused ? (
        <div role="status" className="flex flex-wrap items-center gap-3 rounded-card border border-warning/40 bg-warning/10 px-4 py-3">
          <PauseCircle className="size-4 shrink-0 text-warning" aria-hidden="true" />
          <p className="min-w-0 flex-1 basis-56 text-[13px] text-text">{PAUSED_AFTER_ROLLBACKS}</p>
          <Button size="sm" variant="secondary" disabled={busy} onClick={onResume}>
            Turn back on
          </Button>
        </div>
      ) : null}
      {watch ? (
        <div className="flex flex-wrap items-center gap-3 rounded-card border border-border bg-surface px-4 py-3">
          <Eye className="size-4 shrink-0 text-muted" aria-hidden="true" />
          <p className="min-w-0 flex-1 basis-56 text-[13px] text-text">{watchText(watch)}</p>
          {canUndo(watch) ? (
            <Button size="sm" variant="secondary" disabled={busy} onClick={onUndo}>
              Undo
            </Button>
          ) : null}
        </div>
      ) : null}
    </div>
  );
}

/** The view with its Undo confirmation. `onUndo` runs once the owner confirms. */
export function ReleaseWatchPanel(props: Omit<ReleaseWatchViewProps, "onUndo"> & { onUndo: () => Promise<void> }) {
  const [asking, setAsking] = useState(false);
  const p = props.watch?.previous;
  return (
    <>
      <ReleaseWatchView {...props} onUndo={() => setAsking(true)} />
      <ConfirmDialog
        open={asking && p != null}
        onOpenChange={setAsking}
        title={p != null ? undoQuestion(p) : ""}
        description="History is kept: going back is added to the list, and you can switch again."
        confirmLabel="Undo"
        onConfirm={props.onUndo}
      />
    </>
  );
}
