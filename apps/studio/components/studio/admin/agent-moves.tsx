"use client";

import { useEffect, useState } from "react";
import { errorMessage } from "@/lib/api";
import {
  getAgentMoves,
  startAgentMove,
  startAgentTidy,
  type AgentMoveGroup,
  type AgentMoveOutcome,
  type AgentMoveRow,
  type AgentMovesOverview,
} from "@/lib/data";
import { ConfirmDialog } from "@/components/studio/confirm-dialog";
import { Button } from "@/components/ui/button";
import { Skeleton } from "@/components/ui/skeleton";

export const INTRO =
  "Agents made before Zerolag ran them itself still live in their own containers. Moving one keeps its address, key and history; tasks it is running get up to five minutes to finish.";
export const NO_DOCKER = "This copy of Zerolag can't reach Docker, so nothing can be moved from here.";
export const TIDY_CONFIRM =
  "This deletes the moved agents' old volumes and images and leftover Try storage. Their history is already inside Zerolag. This can't be undone.";
export const POLL_MS = 3000;

export const GROUP_LABEL: Record<AgentMoveGroup, string> = {
  container: "Container",
  copy_owed: "History to copy",
  volume: "Old storage",
};
export const OUTCOME_LABEL: Record<AgentMoveOutcome, string> = {
  moved: "Moved",
  skipped: "Skipped",
  failed: "Failed",
  nothing: "Nothing to move",
  tidied: "Tidied",
};

const NOUNS: Record<string, [string, string]> = {
  runs: ["run", "runs"],
  memories: ["memory", "memories"],
  tasks: ["task", "tasks"],
  volumes: ["volume", "volumes"],
  images: ["image", "images"],
  try_volumes: ["Try volume", "Try volumes"],
  orphan_containers: ["leftover container", "leftover containers"],
};

/** "12 runs, 3 memories, 1 task"; zero counts are left out. */
export function countsLine(counts: Record<string, number> | null | undefined): string {
  return Object.entries(counts ?? {})
    .filter(([, n]) => n > 0)
    .map(([k, n]) => {
      const [one, many] = NOUNS[k] ?? [k.replace(/_/g, " "), k.replace(/_/g, " ")];
      return `${n} ${n === 1 ? one : many}`;
    })
    .join(", ");
}

export const isRunning = (o: AgentMovesOverview | null) => o?.run?.status === "running";

/** Reload every `ms` while `isRunning`, until stopped. Returns the stop function. */
export function pollWhileRunning(
  load: () => Promise<AgentMovesOverview>,
  onData: (o: AgentMovesOverview) => void,
  ms = POLL_MS,
): () => void {
  let live = true;
  let timer: ReturnType<typeof setTimeout> | undefined;
  const tick = async () => {
    try {
      const o = await load();
      if (!live) return;
      onData(o);
      if (isRunning(o)) timer = setTimeout(tick, ms);
    } catch {
      if (live) timer = setTimeout(tick, ms);
    }
  };
  timer = setTimeout(tick, ms);
  return () => {
    live = false;
    if (timer) clearTimeout(timer);
  };
}

export function AgentMovesView({
  data,
  busy,
  error,
  onMove,
  onMoveAll,
  onTidy,
}: {
  data: AgentMovesOverview;
  busy?: boolean;
  error?: string | null;
  onMove: (projectId: string) => void;
  onMoveAll: () => void;
  onTidy: () => void;
}) {
  const running = isRunning(data) || !!busy;
  const moveOff = running || !data.docker;
  const report = data.move?.moves ?? [];
  const tidy = data.run?.kind === "tidy" ? data.run : null;
  return (
    <div>
      <p className="text-[15px] text-muted">{INTRO}</p>
      {!data.docker ? <p className="mt-3 text-[13px] text-danger">{NO_DOCKER}</p> : null}
      {error ? (
        <p role="alert" className="mt-3 text-[13px] text-danger">
          {error}
        </p>
      ) : null}
      {running ? <p className="mt-3 text-[13px] text-muted">{data.run?.kind === "tidy" ? "Tidying…" : "Moving…"}</p> : null}

      <div className="mt-4 flex items-center justify-between gap-3">
        <h3 className="text-[15px] font-medium text-text">Still to move</h3>
        <Button size="sm" disabled={moveOff || data.pending.length === 0} onClick={onMoveAll}>
          Move all
        </Button>
      </div>
      {data.pending.length === 0 ? (
        <p className="py-3 text-[15px] text-muted">Nothing left to move.</p>
      ) : (
        <ul className="divide-y divide-border">
          {data.pending.map((p) => (
            <li key={p.projectId} className="flex flex-wrap items-center justify-between gap-x-4 gap-y-1 py-3">
              <div className="min-w-0">
                <p className="truncate text-[15px] text-text">{p.name}</p>
                <p className="text-[13px] text-muted">{GROUP_LABEL[p.group]}</p>
              </div>
              <Button variant="secondary" size="sm" disabled={moveOff} onClick={() => onMove(p.projectId)}>
                Move
              </Button>
            </li>
          ))}
        </ul>
      )}

      {report.length > 0 ? (
        <div className="mt-5">
          <h3 className="text-[15px] font-medium text-text">Last move</h3>
          <ReportTable rows={report} />
        </div>
      ) : null}

      {tidy ? (
        <p className="mt-4 text-[13px] text-muted">
          {tidy.status === "running"
            ? "Tidying…"
            : tidy.status === "interrupted"
              ? "The last tidy didn't finish; tidy again to retry."
              : `Last tidy removed ${countsLine(tidy.counts) || "nothing"}.`}
        </p>
      ) : null}

      <div className="mt-5 flex justify-end">
        <Button variant="secondary" size="sm" disabled={running || !data.docker || data.pending.length > 0} onClick={onTidy}>
          Remove old storage
        </Button>
      </div>
    </div>
  );
}

export function ReportTable({ rows }: { rows: AgentMoveRow[] }) {
  return (
    <table className="mt-2 w-full text-left text-[13px]">
      <thead className="text-muted">
        <tr>
          <th className="py-1.5 pr-3 font-medium">Agent</th>
          <th className="py-1.5 pr-3 font-medium">Outcome</th>
          <th className="py-1.5 pr-3 font-medium">Reason</th>
          <th className="py-1.5 font-medium">Moved</th>
        </tr>
      </thead>
      <tbody className="divide-y divide-border align-top">
        {rows.map((r) => (
          <tr key={r.projectId}>
            <td className="py-2 pr-3 text-text">{r.name}</td>
            <td className="py-2 pr-3 text-text">{OUTCOME_LABEL[r.outcome] ?? r.outcome}</td>
            <td className="py-2 pr-3 text-muted">{r.reason ?? ""}</td>
            <td className="py-2 text-muted tabular-nums">{countsLine(r.counts)}</td>
          </tr>
        ))}
      </tbody>
    </table>
  );
}

/** What the buttons do. Tidy only opens the confirm; the tidy call waits for onConfirmTidy. */
export function moveActions(d: {
  busy: () => boolean;
  setBusy: (b: boolean) => void;
  setError: (e: string | null) => void;
  setConfirm: (open: boolean) => void;
  reload: () => Promise<unknown>;
  startMove: (projectId?: string) => Promise<unknown>;
  startTidy: () => Promise<unknown>;
}) {
  async function act(start: () => Promise<unknown>, fallback: string) {
    if (d.busy()) return;
    d.setBusy(true);
    d.setError(null);
    try {
      await start();
      await d.reload();
    } catch (e) {
      d.setError(errorMessage(e, fallback));
    } finally {
      d.setBusy(false);
    }
  }
  const moveFail = "Couldn't start the move — try again.";
  return {
    onMove: (projectId: string) => void act(() => d.startMove(projectId), moveFail),
    onMoveAll: () => void act(() => d.startMove(), moveFail),
    onTidy: () => d.setConfirm(true),
    onConfirmTidy: () => act(() => d.startTidy(), "Couldn't start the tidy — try again."),
  };
}

export function AgentMovesSection() {
  const [data, setData] = useState<AgentMovesOverview | null>(null);
  const [loadError, setLoadError] = useState<string | null>(null);
  const [error, setError] = useState<string | null>(null);
  const [busy, setBusy] = useState(false);
  const [confirm, setConfirm] = useState(false);
  const running = isRunning(data);

  useEffect(() => {
    let live = true;
    getAgentMoves().then(
      (o) => live && setData(o),
      (e) => live && setLoadError(errorMessage(e, "Couldn't load the moves — try again.")),
    );
    return () => {
      live = false;
    };
  }, []);

  // While a run is running, reload every few seconds; it stops itself when the run ends.
  useEffect(() => (running ? pollWhileRunning(getAgentMoves, setData) : undefined), [running]);

  const reload = async () => setData(await getAgentMoves());

  const actions = moveActions({
    busy: () => busy,
    setBusy,
    setError,
    setConfirm,
    reload,
    startMove: startAgentMove,
    startTidy: startAgentTidy,
  });

  if (loadError && !data) return <p className="text-[15px] text-danger">{loadError}</p>;
  if (!data) return <Skeleton className="h-28 rounded-card" />;
  return (
    <>
      <AgentMovesView
        data={data}
        busy={busy}
        error={error}
        onMove={actions.onMove}
        onMoveAll={actions.onMoveAll}
        onTidy={actions.onTidy}
      />
      <ConfirmDialog
        open={confirm}
        onOpenChange={setConfirm}
        title="Remove old storage?"
        description={TIDY_CONFIRM}
        confirmLabel="Remove old storage"
        destructive
        onConfirm={actions.onConfirmTidy}
      />
    </>
  );
}
