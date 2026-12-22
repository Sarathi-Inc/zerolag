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
import { useRefreshAgent } from "@/components/studio/agent-context";
import { useSessionEmail } from "@/components/studio/session";
import { ConfirmDialog } from "@/components/studio/confirm-dialog";
import { EmptyState } from "@/components/studio/empty-state";
import { ImprovePanel, canImprove, triggerText } from "@/components/studio/improve-panel";
import { SavedTests } from "@/components/studio/saved-tests";
import { Scorecard, ruleText } from "@/components/studio/scorecard";
import { Button } from "@/components/ui/button";
import { Skeleton } from "@/components/ui/skeleton";

export function testsText(v: Pick<AgentVersion, "casesPassed" | "casesTotal">): string {
  return `Tests: ${v.casesPassed}/${v.casesTotal}`;
}

/** "8 Dec 2026", or "" when missing. */
export function dayText(iso: string | null): string {
  if (!iso) return "";
  const d = new Date(iso);
  return Number.isNaN(d.getTime()) ? "" : d.toLocaleDateString("en-GB", { day: "numeric", month: "short", year: "numeric" });
}

/** The version button: Learning says "Go back" (a bare list, as in tests, says "Revert"). */
export const revertLabel = (n: number, goBack: boolean) => (goBack ? `Go back to v${n}` : `Revert to v${n}`);

/** The confirmation before going back to an earlier version; a live agent is redeployed with it. */
export const goBackQuestion = (n: number, live = false) =>
  `Go back to v${n}?${live ? " Deployed agents are redeployed with it." : ""}`;

/** What Learning says a version is. An AI employee is never built or deployed: its versions are
 *  its approved plan with its learned rules; an agent's are its ready builds. */
export function learningIntro(employee: boolean): string {
  return employee
    ? "Each approved plan and each approved improvement is a version. Go back switches it to an earlier version's learned rules, in one click."
    : "Each ready build and each approved improvement is a version. Go back switches the agent to an earlier one, in one click.";
}

/** Shown in place of saved tests for an agent that can't have them (a long-running agent). */
export const NO_SAVED_TESTS = "Saved tests aren't available for this kind of agent.";

export { triggerText };

/** A rebuild's check against the saved tests: the rules it failed, in plain words (a warning). */
export const checkText = (warnings: string[]) => `Checked against your tests: ${warnings.map(ruleText).join(", ")}.`;

/** Said next to the time of a change the agent made by itself (a rollback). */
export const BY_ITSELF = "by itself";

/** Said of a change someone the agent is shared with made. */
export const BY_COLLABORATOR = "by a collaborator";

/** Said of a change the owner's AI tool made with a personal token (to the owner, then to a
 *  collaborator). */
export const BY_YOUR_TOOL = "from your AI tool";
export const BY_OWNERS_TOOL = "from the owner's AI tool";

/** Said, to a collaborator, of a change the owner made. */
export const BY_OWNER = "by the owner";

/** Said of a co-editor's change when their email isn't given (to an outside collaborator). */
export const BY_COEDITOR = "by a co-editor";

/** A Changes line that is not a version: who made it is named unless it was the reader (the
 *  owner reading their own; `me`, the reader's email, for a co-editor's own). An outside
 *  collaborator is never "you": the server doesn't say which. */
export function changeLineText(
  c: Pick<ChangeLine, "summary" | "actor" | "actorEmail">,
  when: string,
  collaborator = false,
  me: string | null = null,
): string {
  if (c.actor === "editor") {
    const who = !c.actorEmail ? BY_COEDITOR : c.actorEmail === me ? "by you" : `by ${c.actorEmail}`;
    return `${c.summary} · ${who} · ${when}`;
  }
  if (c.actor === "collaborator") return `${c.summary} · ${BY_COLLABORATOR} · ${when}`;
  if (c.actor === "token") return `${c.summary} · ${collaborator ? BY_OWNERS_TOOL : BY_YOUR_TOOL} · ${when}`;
  if (c.actor !== "agent" && collaborator) return `${c.summary} · ${BY_OWNER} · ${when}`;
  return `${c.summary} · ${when}`;
}

/** Who made a version, when it was a collaborator or a co-editor (the reader's own: "By you"). */
export function versionByline(c: Pick<ChangeLine, "actor" | "actorEmail">, me: string | null = null): string | null {
  if (c.actor === "collaborator") return "By a collaborator";
  if (c.actor !== "editor") return null;
  return !c.actorEmail ? "By a co-editor" : c.actorEmail === me ? "By you" : `By ${c.actorEmail}`;
}

/** Fired on `window` after something outside the list (Undo in Self-improvement) changed the
 *  agent's versions: the list reads them again. */
export const CHANGES_EVENT = "zerolag:changes";

export const fromFeedbackText = (n: number) => `From ${n} feedback ${n === 1 ? "item" : "items"}`;

/** What an approved improvement came from, how it compared, and its instruction change. */
function ImprovementDetails({ i, collaborator }: { i: VersionImprovement; collaborator: boolean }) {
  const approved = dayText(i.approvedAt);
  return (
    <div className="mt-1 flex flex-col gap-1 text-[13px] text-muted">
      <p>
        {[triggerText(i.trigger, collaborator), fromFeedbackText(i.feedbackCount), `${i.livePassed}/${i.liveTotal} → ${i.candidatePassed}/${i.candidateTotal}`, approved ? `Approved ${approved}` : null]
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
  byline,
  collaborator,
}: {
  v: AgentVersion;
  /** who made it, when it wasn't the owner ("By a collaborator", a co-editor's email) */
  byline: string | null;
  /** the reader is a collaborator */
  collaborator: boolean;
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
        {byline ? <p className="text-[13px] text-muted">{byline}</p> : null}
        {v.improvement ? <ImprovementDetails i={v.improvement} collaborator={collaborator} /> : null}
        {v.check && v.check.warnings.length > 0 ? (
          <div className="mt-1 flex flex-col gap-1 text-[13px] text-warning">
            <p>{checkText(v.check.warnings)}</p>
            {v.check.scorecard ? (
              <details className="text-muted">
                <summary className="w-fit cursor-pointer">See the scorecard</summary>
                <div className="mt-2">
                  <Scorecard card={v.check.scorecard} />
                </div>
              </details>
            ) : null}
          </div>
        ) : null}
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
  canRevert = true,
  collaborator = false,
  me = null,
  onRevert,
}: {
  /** the reader is a collaborator: who-did-what reads from their side */
  collaborator?: boolean;
  /** the reader's email: a co-editor's own lines read "by you" */
  me?: string | null;
  data: Changes;
  busy: boolean;
  employee?: boolean;
  /** false for a collaborator: only the owner goes back */
  canRevert?: boolean;
  /** Learning's wording: "Go back to vN" */
  goBack?: boolean;
  onRevert: (n: number) => void;
}) {
  const currentPlan = data.versions.find((v) => v.number === data.current)?.planVersion;
  const bylines = new Map(
    data.changes
      .filter((c) => c.kind === "version" && (c.actor === "collaborator" || c.actor === "editor"))
      .map((c) => [c.versionNumber, versionByline(c, me)]),
  );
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
          canRevert={canRevert && (!employee || v.planVersion === currentPlan)}
          byline={bylines.get(v.number) ?? null}
          collaborator={collaborator}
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
            {c.actor === "agent" ? (
              <>
                {c.summary}
                {c.summary.includes(BY_ITSELF) ? null : ` · ${BY_ITSELF}`} · {relativeTime(c.createdAt)}
                {c.reason && !c.summary.includes(c.reason) ? <span className="block">{c.reason}</span> : null}
              </>
            ) : (
              <>{changeLineText(c, relativeTime(c.createdAt), collaborator, me)}</>
            )}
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

/** Learning's versions for an agent Zerolag built or an AI employee: a waiting proposal and
 *  Improve first, then its versions (the "vN" everywhere) with Go back, then its saved tests. A
 *  long-running agent has no improver or saved tests, and says so. */
export function ProjectChanges({
  projectId,
  template = "chat",
  collaborator = false,
  editor = false,
}: {
  projectId: string;
  template?: string;
  /** the reader isn't the owner: no Go back */
  collaborator?: boolean;
  /** the reader is a co-editor: Approve stays (an outside collaborator has none) */
  editor?: boolean;
}) {
  const me = useSessionEmail();
  const employee = template === "employee";
  const saved = canImprove(template);
  const [data, setData] = useState<Changes | null>(null);
  const [failed, setFailed] = useState(false);
  const [attempt, setAttempt] = useState(0);
  const [asking, setAsking] = useState<number | null>(null);
  const [busy, setBusy] = useState(false);
  const [error, setError] = useState<string | null>(null);
  const refreshAgent = useRefreshAgent();

  // An approval or a revert changes the live version and its saved-test numbers: the header
  // (an AI employee's "vN" and "x/y tests" chips) re-reads them through the layout.
  const changed = useCallback(
    (c: Changes) => {
      setData(c);
      void refreshAgent().catch(() => {});
    },
    [refreshAgent],
  );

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

  // Undo in Self-improvement went back a version: read the versions again
  useEffect(() => {
    const again = () => setAttempt((n) => n + 1);
    window.addEventListener(CHANGES_EVENT, again);
    return () => window.removeEventListener(CHANGES_EVENT, again);
  }, []);

  const revert = useCallback(
    async (n: number) => {
      setBusy(true);
      setError(null);
      try {
        changed(await revertToVersion(projectId, n));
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
    [projectId, changed],
  );

  return (
    <div className="flex flex-col gap-8">
      {saved ? (
        <section aria-labelledby="proposal-h" className="flex flex-col gap-4">
          <h2 id="proposal-h" className="sr-only">
            Proposal
          </h2>
          <ImprovePanel
            projectId={projectId}
            current={data?.current}
            onChanges={changed}
            employee={employee}
            collaborator={collaborator}
            editor={editor}
          />
        </section>
      ) : null}
      <section aria-labelledby="chg-h" className="flex flex-col gap-4">
        <div>
          <h2 id="chg-h" className="text-xl font-semibold text-text">
            Versions
          </h2>
          <p className="mt-1 text-[13px] text-muted">{learningIntro(employee)}</p>
        </div>
        {error ? (
          <p role="alert" className="text-[13px] text-danger">
            {error}
          </p>
        ) : null}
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
          <ChangesList data={data} busy={busy} employee={employee} goBack canRevert={!collaborator} collaborator={collaborator} me={me} onRevert={setAsking} />
        )}
      </section>
      {saved ? (
        <SavedTests
          projectId={projectId}
          // an AI employee's saved tests run on its current version only
          versions={(data?.versions ?? []).filter((v) => !employee || v.number === data?.current)}
          current={data?.current ?? null}
          employee={employee}
          collaborator={collaborator}
        />
      ) : (
        <section aria-labelledby="saved-h" className="flex flex-col gap-2">
          <h2 id="saved-h" className="text-xl font-semibold text-text">
            Saved tests
          </h2>
          <p className="text-[15px] text-muted">{NO_SAVED_TESTS}</p>
        </section>
      )}
      <ConfirmDialog
        open={asking !== null}
        onOpenChange={(o) => !o && setAsking(null)}
        title={asking === null ? "" : goBackQuestion(asking, !employee && data?.live != null)}
        description="History is kept: going back is added to the list, and you can switch again."
        confirmLabel="Go back"
        onConfirm={() => (asking !== null ? revert(asking) : undefined)}
      />
    </div>
  );
}
