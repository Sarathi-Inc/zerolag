"use client";

import { useCallback, useEffect, useState } from "react";
import { CloudOff, History } from "lucide-react";
import { ApiError, errorMessage } from "@/lib/api";
import {
  getChanges,
  revertToVersion,
  type Changes,
  type AgentVersion,
  type ChangeLine,
  type VersionImprovement,
} from "@/lib/data";
import { relativeTime } from "@/components/studio/agent-row";
import { ConfirmDialog } from "@/components/studio/confirm-dialog";
import { EmptyState } from "@/components/studio/empty-state";
import { ImprovePanel, canImprove } from "@/components/studio/improve-panel";
import { SavedTests } from "@/components/studio/saved-tests";
import { Button } from "@/components/ui/button";
import { Skeleton } from "@/components/ui/skeleton";

/** The confirmation text before a revert; a live agent is redeployed with the old build. */
export function revertQuestion(n: number, live: boolean): string {
  return `Revert to v${n}?${live ? " Deployed agents are redeployed with it." : ""}`;
}

export function testsText(v: Pick<AgentVersion, "casesPassed" | "casesTotal">): string {
  return `Tests: ${v.casesPassed}/${v.casesTotal}`;
}

/** "8 Dec 2026", or "" when missing. */
export function dayText(iso: string | null): string {
  if (!iso) return "";
  const d = new Date(iso);
  return Number.isNaN(d.getTime()) ? "" : d.toLocaleDateString("en-GB", { day: "numeric", month: "short", year: "numeric" });
}

/** What the Changes tab says a version is. An AI employee is never built or deployed: its
 *  versions are its approved plan with its learned rules. */
export function changesIntro(employee: boolean): string {
  return employee
    ? "Each approved plan and each approved improvement is saved as a version. Revert switches the AI employee back to an earlier version's learned rules."
    : "Each ready build is saved as a version. Revert switches the agent back to an earlier one.";
}

/** The version button: an AI employee's Learning says "Go back", the agent's Changes "Revert". */
export const revertLabel = (n: number, goBack: boolean) => (goBack ? `Go back to v${n}` : `Revert to v${n}`);

/** The confirmation before going back to an AI employee's earlier version. */
export const goBackQuestion = (n: number) => `Go back to v${n}?`;

export const learningIntro =
  "Each approved plan and each approved improvement is a version. Go back switches it to an earlier version's learned rules, in one click.";

export const fromFeedbackText = (n: number) => `From ${n} feedback ${n === 1 ? "item" : "items"}`;

/** What an approved improvement came from, how it compared, and its instruction change. */
function ImprovementDetails({ i }: { i: VersionImprovement }) {
  const approved = dayText(i.approvedAt);
  return (
    <div className="mt-1 flex flex-col gap-1 text-[13px] text-muted">
      <p>
        {[fromFeedbackText(i.feedbackCount), `${i.livePassed}/${i.liveTotal} → ${i.candidatePassed}/${i.candidateTotal}`, approved ? `Approved ${approved}` : null]
          .filter(Boolean)
          .join(" · ")}
      </p>
      <details>
        <summary className="cursor-pointer w-fit">See the instruction change</summary>
        <div className="mt-2 overflow-x-auto rounded-input border border-border bg-bg py-2 font-mono">
          {i.diff.length === 0 ? (
            <p className="px-3">No change to the learned rules.</p>
          ) : (
            i.diff.map((l, n) => (
              <p
                key={n}
                data-op={l.op}
                className={
                  "px-3 whitespace-pre-wrap " +
                  (l.op === "+" ? "bg-success/10 text-success" : l.op === "-" ? "bg-danger/10 text-danger" : "text-muted")
                }
              >
                {`${l.op} ${l.text}`}
              </p>
            ))
          )}
        </div>
      </details>
    </div>
  );
}

function VersionItem({
  v,
  current,
  live,
  busy,
  employee,
  canRevert,
  goBack,
  onRevert,
}: {
  v: AgentVersion;
  current: boolean;
  live: boolean;
  busy: boolean;
  employee: boolean;
  canRevert: boolean;
  goBack: boolean;
  onRevert: (n: number) => void;
}) {
  return (
    <li className="flex flex-wrap items-start gap-x-3 gap-y-3 p-4">
      <span className="flex h-10 min-w-10 shrink-0 items-center justify-center rounded-input bg-primary-soft px-2 font-mono text-[13px] font-medium text-text">
        v{v.number}
      </span>
      <div className="min-w-0 flex-1 basis-56">
        <p className="text-[15px] text-text">{v.summary}</p>
        <p className="text-[13px] text-muted">
          {/* an AI employee's version has no build, so no build test results */}
          {employee ? relativeTime(v.createdAt) : `${relativeTime(v.createdAt)} · ${testsText(v)}`}
        </p>
        {v.improvement ? <ImprovementDetails i={v.improvement} /> : null}
      </div>
      <div className="flex shrink-0 items-center gap-2 self-center">
        {live ? (
          <span className="rounded-full bg-primary-soft px-2 py-0.5 text-xs font-medium text-text">Live</span>
        ) : current ? (
          <span className="rounded-full bg-surface-muted px-2 py-0.5 text-xs font-medium text-text">Current</span>
        ) : null}
        {!current && canRevert ? (
          <Button variant="secondary" disabled={busy} onClick={() => onRevert(v.number)}>
            {revertLabel(v.number, goBack)}
          </Button>
        ) : null}
      </div>
    </li>
  );
}

/**
 * The agent's history, newest first: versions with their test results and a Revert button,
 * and the other changes (a revert, a saved test added, edited or removed) as plain lines.
 * A deployed agent shows `Live` on the version it runs (with Revert too when another version is
 * the pinned one); the pinned one shows `Current`. An AI employee's versions show no build test results,
 * and no Revert on a version made from another plan than the current version's (the server refuses it).
 */
export function ChangesList({
  data,
  busy,
  employee = false,
  goBack = false,
  onRevert,
}: {
  data: Changes;
  busy: boolean;
  employee?: boolean;
  /** Learning's wording: "Go back to vN" */
  goBack?: boolean;
  onRevert: (n: number) => void;
}) {
  const currentPlan = data.versions.find((v) => v.number === data.current)?.planVersion;
  type Row = { at: string; node: React.ReactNode };
  const rows: Row[] = [
    ...data.versions.map((v) => ({
      at: v.createdAt,
      node: (
        <VersionItem
          key={`v${v.number}`}
          v={v}
          current={v.number === data.current}
          live={v.number === data.live}
          busy={busy}
          employee={employee}
          canRevert={!employee || v.planVersion === currentPlan}
          goBack={goBack}
          onRevert={onRevert}
        />
      ),
    })),
    ...data.changes
      .filter((c: ChangeLine) => c.kind !== "version")
      .map((c) => ({
        at: c.createdAt,
        node: (
          <li key={`c${c.id}`} className="px-4 py-3 text-[13px] text-muted">
            {c.summary} · {relativeTime(c.createdAt)}
          </li>
        ),
      })),
  ].sort((a, b) => (a.at < b.at ? 1 : a.at > b.at ? -1 : 0));
  return (
    <ul aria-label={goBack ? "Versions" : "Changes"} className="divide-y divide-border rounded-card border border-border bg-surface">
      {rows.map((r) => r.node)}
    </ul>
  );
}

/** The Changes tab of an agent Zerolag built: its versions, one-click revert, and saved tests.
 *  In an AI employee's Learning (`learning`), a waiting proposal comes first, then the versions
 *  with Go back, then the saved tests. */
export function ProjectChanges({
  projectId,
  template = "chat",
  learning = false,
}: {
  projectId: string;
  template?: string;
  learning?: boolean;
}) {
  const employee = template === "employee";
  const [data, setData] = useState<Changes | null>(null);
  const [failed, setFailed] = useState(false);
  const [attempt, setAttempt] = useState(0);
  const [asking, setAsking] = useState<number | null>(null);
  const [busy, setBusy] = useState(false);
  const [error, setError] = useState<string | null>(null);

  useEffect(() => {
    let live = true;
    getChanges(projectId).then(
      (d) => live && setData(d),
      () => live && setFailed(true),
    );
    return () => {
      live = false;
    };
  }, [projectId, attempt]);

  const revert = useCallback(
    async (n: number) => {
      setBusy(true);
      setError(null);
      try {
        setData(await revertToVersion(projectId, n));
        setAsking(null);
      } catch (e) {
        setAsking(null);
        setError(errorMessage(e, "Zerolag couldn't revert — try again."));
        // a 409/404 means the state moved on: show what is true now
        if (e instanceof ApiError) getChanges(projectId).then(setData, () => {});
      } finally {
        setBusy(false);
      }
    },
    [projectId],
  );

  const improve = canImprove(template) ? (
    <ImprovePanel projectId={projectId} current={data?.current} onChanges={setData} employee={employee} />
  ) : null;
  return (
    <div className="flex flex-col gap-8">
      {learning && improve ? (
        <section aria-label="Proposal and improve" className="flex flex-col gap-4">
          {improve}
        </section>
      ) : null}
      <section aria-labelledby="chg-h" className="flex flex-col gap-4">
        <div>
          <h2 id="chg-h" className="text-xl font-semibold text-text">
            {learning ? "Versions" : "Changes"}
          </h2>
          <p className="mt-1 text-[13px] text-muted">{learning ? learningIntro : changesIntro(employee)}</p>
        </div>
        {learning ? null : improve}
        {error ? (
          <p role="alert" className="text-[13px] text-danger">
            {error}
          </p>
        ) : null}
        {failed ? (
          <EmptyState
            icon={CloudOff}
            title="Can't load the changes"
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
        ) : !data ? (
          <div aria-busy="true" className="flex flex-col gap-3">
            {[0, 1].map((n) => (
              <Skeleton key={n} className="h-[72px] rounded-card" />
            ))}
          </div>
        ) : data.versions.length === 0 && data.changes.length === 0 ? (
          <EmptyState
            icon={History}
            title="No versions yet"
            body={employee ? "Each approved plan is saved here as a version." : "Each ready build is saved here as a version."}
          />
        ) : (
          <ChangesList data={data} busy={busy} employee={employee} goBack={learning} onRevert={setAsking} />
        )}
      </section>
      <SavedTests
        projectId={projectId}
        // an AI employee's saved tests run on its current version only
        versions={(data?.versions ?? []).filter((v) => !employee || v.number === data?.current)}
        current={data?.current ?? null}
        employee={employee}
      />
      <ConfirmDialog
        open={asking !== null}
        onOpenChange={(o) => !o && setAsking(null)}
        title={asking === null ? "" : learning ? goBackQuestion(asking) : revertQuestion(asking, data?.live != null)}
        description={
          learning
            ? "History is kept: going back is added to the list, and you can switch again."
            : "History is kept: the revert is added to the list, and you can switch back."
        }
        confirmLabel={learning ? "Go back" : "Revert"}
        onConfirm={() => (asking !== null ? revert(asking) : undefined)}
      />
    </div>
  );
}
