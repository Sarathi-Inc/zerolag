"use client";

import { useCallback, useEffect, useState } from "react";
import Link from "next/link";
import { toast } from "sonner";
import { ApiError, errorMessage } from "@/lib/api";
import {
  approveImprovement,
  discardImprovement,
  getChanges,
  getLatestImprovement,
  retryImprovement,
  startImprovement,
  type Changes,
  type DiffLine,
  type Improvement,
  type LatestImprovement,
} from "@/lib/data";
import { HIDDEN_CASE, inputPreview } from "@/components/studio/saved-tests";
import { whoText } from "@/components/studio/project-feedback";
import { Scorecard, warningsOf } from "@/components/studio/scorecard";
import { Button, buttonVariants } from "@/components/ui/button";
import { builderAskPath } from "@/lib/builder-ask";
import { cn } from "@/lib/utils";

export const IMPROVE_POLL_MS = 3000;
export const MAX_POLL_FAILURES = 30;
export const MAX_SENTENCE = 200;
export const MAX_REASON = 300;

/** Shown to a collaborator in place of Approve. */
export const OWNER_APPROVES = "Only the agent's owner can approve this change.";

/** Chat and io agents and AI employees learn from feedback. */
export const canImprove = (template: string) => template === "chat" || template === "io" || template === "employee";

/** What the panel calls what it improves, inside the workspace. */
const subject = (employee: boolean) => (employee ? "AI employee" : "agent");

/** The banner shown when Zerolag suggests improving. */
/** The builder chat message for a failure learned rules can't fix (the owner still sends it). */
export const builderAskText = (reason: string) =>
  `My agent's tests fail and learned rules can't fix it: ${reason} Please change the plan so it can.`;

/** The agent's builder chat with that message in its composer. */
export const builderAskHref = (projectId: string, reason: string) => builderAskPath(projectId, builderAskText(reason));

/** A built chat or io agent's plan can't change in the builder yet: its request is copied instead. */
export const BUILT_PLAN_LATER = "Changing a built agent's plan in the builder is coming later.";

/** Copy the builder request's message (the one the builder would get). */
export async function copyBuilderRequest(reason: string): Promise<void> {
  await navigator.clipboard.writeText(builderAskText(reason));
}

export const suggestText = (n: number, employee = false) => `${n} fixes from feedback are waiting. Improve the ${subject(employee)}?`;

/** "v5: 14/17 → v6: 16/17", the live version against the candidate. */
export function compareText(i: Pick<Improvement, "baseVersion" | "proposedVersion" | "livePassed" | "liveTotal" | "candidatePassed" | "candidateTotal">): string {
  const live = i.baseVersion !== null ? `v${i.baseVersion}` : "live";
  const cand = i.proposedVersion !== null ? `v${i.proposedVersion}` : "candidate";
  return `${live}: ${i.livePassed}/${i.liveTotal} → ${cand}: ${i.candidatePassed}/${i.candidateTotal}`;
}

/**
 * Approve with the owner's sentence: sent only when they changed it (trimmed, not empty), so the
 * server otherwise keeps the improver's own. `acceptWarnings`: the owner chose Approve anyway.
 */
export function approveWith(
  approve: (projectId: string, iid: string, sentence?: string, acceptWarnings?: boolean) => Promise<Changes>,
  projectId: string,
  imp: Pick<Improvement, "id" | "sentence">,
  edited: string,
  acceptWarnings = false,
): Promise<Changes> {
  const s = edited.trim();
  return approve(projectId, imp.id, s && s !== (imp.sentence ?? "").trim() ? s : undefined, acceptWarnings);
}

/**
 * Follow a running improvement until it ends: `/latest` every 3 s. Stops with a plain message on
 * a 4xx, or after too many failures in a row (5xx or network).
 */
export async function followImprovement(opts: {
  get: () => Promise<LatestImprovement>;
  onLatest: (l: LatestImprovement) => void;
  onError: (message: string) => void;
  isLive: () => boolean;
  sleep?: (ms: number) => Promise<void>;
}): Promise<void> {
  const sleep = opts.sleep ?? ((ms) => new Promise<void>((r) => setTimeout(r, ms)));
  let failures = 0;
  for (;;) {
    await sleep(IMPROVE_POLL_MS);
    if (!opts.isLive()) return;
    try {
      const l = await opts.get();
      if (!opts.isLive()) return;
      failures = 0;
      opts.onLatest(l);
      if (l.improvement?.status !== "running") return;
    } catch (e) {
      if (!opts.isLive()) return;
      if (e instanceof ApiError && e.status >= 400 && e.status < 500) return opts.onError(e.detail);
      if (++failures >= MAX_POLL_FAILURES) return opts.onError("Zerolag lost track of the improvement. Reload the page to see where it is.");
    }
  }
}

/**
 * Run one panel action: busy until it ends, including the reload that follows it, so Approve
 * can't be pressed again on the old state. An action answers with the improvement as it now is,
 * or null to reload; a refusal shows its sentence and reloads the state as it now is.
 */
export async function runAction(opts: {
  call: () => Promise<Improvement | null>;
  fallback: string;
  setBusy: (busy: boolean) => void;
  setError: (error: string | null) => void;
  onImprovement: (i: Improvement) => void;
  reload: () => Promise<void>;
}): Promise<void> {
  opts.setBusy(true);
  opts.setError(null);
  try {
    const next = await opts.call();
    if (next) opts.onImprovement(next);
    else await opts.reload();
  } catch (e) {
    opts.setError(errorMessage(e, opts.fallback));
    if (e instanceof ApiError) await opts.reload();
  } finally {
    opts.setBusy(false);
  }
}

/**
 * Approve and pass the new Changes on. A refusal or a failed redeploy (the version may already be
 * made) reloads the Changes too, so the list shows what is true now; the error still surfaces.
 */
export async function approveAndRefresh(
  approve: () => Promise<Changes>,
  getChanges: () => Promise<Changes>,
  onChanges: (c: Changes) => void,
): Promise<null> {
  try {
    onChanges(await approve());
    return null;
  } catch (e) {
    if (e instanceof ApiError) await getChanges().then(onChanges, () => {});
    throw e;
  }
}

/**
 * Watches the agent's current version: true when it changed since the last value seen (never
 * for the first one, nor while unknown). A revert or an approval closes or ends the proposal on
 * show, so the panel reloads it then, keeping any error it shows.
 */
export function versionWatcher(): (current: number | null | undefined) => boolean {
  let last: number | null | undefined;
  return (current) => {
    if (current === undefined) return false;
    const changed = last !== undefined && current !== last;
    last = current;
    return changed;
  };
}

/** Zerolag's suggestion to improve, above Improve in Learning. */
export function SuggestBanner({ latest, employee = false }: { latest: LatestImprovement | null; employee?: boolean }) {
  if (!latest?.suggest) return null;
  return (
    <div role="status" className="flex flex-wrap items-center gap-x-3 gap-y-1 rounded-card border border-border bg-primary-soft px-4 py-3">
      <p className="text-[15px] text-text">{suggestText(latest.waitingFixes, employee)}</p>
    </div>
  );
}

function Diff({ lines }: { lines: DiffLine[] }) {
  if (lines.length === 0) return <p className="text-[13px] text-muted">No change to the learned rules.</p>;
  return (
    <div aria-label="Instruction change" className="overflow-x-auto rounded-input border border-border bg-bg py-2 font-mono text-[13px]">
      {lines.map((l, n) => (
        <p
          key={n}
          data-op={l.op}
          className={cn(
            "px-3 whitespace-pre-wrap",
            l.op === "+" ? "bg-success/10 text-success" : l.op === "-" ? "bg-danger/10 text-danger" : "text-muted",
          )}
        >
          {`${l.op} ${l.text}`}
        </p>
      ))}
    </div>
  );
}

const mark = (ok: boolean) => (
  <span aria-label={ok ? "Passed" : "Failed"} className={ok ? "text-success" : "text-danger"}>
    {ok ? "✓" : "✗"}
  </span>
);

function Results({ imp }: { imp: Improvement }) {
  if (imp.results.length === 0) return null;
  return (
    <div className="overflow-x-auto rounded-card border border-border">
      <table aria-label="Saved tests, before and after" className="w-full text-left text-[13px]">
        <thead className="bg-surface-muted text-muted">
          <tr>
            <th className="px-3 py-2 font-medium">Case</th>
            <th className="px-3 py-2 font-medium">{imp.baseVersion !== null ? `v${imp.baseVersion}` : "Live"}</th>
            <th className="px-3 py-2 font-medium">{imp.proposedVersion !== null ? `v${imp.proposedVersion}` : "Candidate"}</th>
            <th className="px-3 py-2">
              <span className="sr-only">Result</span>
            </th>
          </tr>
        </thead>
        <tbody className="divide-y divide-border">
          {imp.results.map((r) => (
            <tr key={r.caseId} className={r.regression ? "bg-danger/10 text-danger" : "text-text"}>
              <td className="px-3 py-2">
                <p>{r.hidden ? HIDDEN_CASE : inputPreview(r) || "(empty input)"}</p>
                {(r.failures ?? []).map((f, i) => (
                  <p key={i} className={r.regression ? "text-danger" : "text-muted"}>
                    {f}
                  </p>
                ))}
              </td>
              <td className="px-3 py-2">{mark(r.live)}</td>
              <td className="px-3 py-2">{mark(r.candidate)}</td>
              <td className="px-3 py-2 font-medium">{r.regression ? "Regression" : !r.live && r.candidate ? "Fixed" : ""}</td>
            </tr>
          ))}
        </tbody>
      </table>
    </div>
  );
}

function FeedbackBehind({ imp, collaborator = false }: { imp: Improvement; collaborator?: boolean }) {
  if (imp.feedback.length === 0) return null;
  return (
    <div className="flex flex-col gap-2">
      <p className="text-xs font-medium tracking-[0.08em] text-muted uppercase">The feedback behind it</p>
      <ul aria-label="Feedback behind this proposal" className="divide-y divide-border rounded-card border border-border">
        {imp.feedback.map((i) => (
          <li key={i.id} className="flex flex-col gap-1 px-3 py-2 text-[13px]">
            <p className="text-muted">
              <span className="font-medium text-text">{whoText(i, collaborator)}</span>
              {` · ${i.statusText}`}
            </p>
            {i.correction ? <p className="whitespace-pre-wrap text-text">{i.correction}</p> : null}
          </li>
        ))}
      </ul>
    </div>
  );
}

function DiscardBox({ disabled, onDiscard }: { disabled: boolean; onDiscard: (reason: string) => void }) {
  const [open, setOpen] = useState(false);
  const [reason, setReason] = useState("");
  return open ? (
    <div className="flex flex-wrap items-center gap-2">
      <input
        aria-label="Why discard it? (optional)"
        placeholder="Why? (optional)"
        maxLength={MAX_REASON}
        value={reason}
        onChange={(e) => setReason(e.target.value)}
        className="rounded-input border border-border bg-bg px-2 py-1.5 text-[13px] text-text"
      />
      <Button size="sm" variant="secondary" disabled={disabled} onClick={() => onDiscard(reason.trim())}>
        Confirm discard
      </Button>
      <Button size="sm" variant="tertiary" onClick={() => setOpen(false)}>
        Cancel
      </Button>
    </div>
  ) : (
    <Button variant="secondary" disabled={disabled} onClick={() => setOpen(true)}>
      Discard
    </Button>
  );
}

/** Who started an improvement (in Changes and on the proposal). `collaborator`: the reader is
 *  one, so the owner's is "Started by the owner". */
export function triggerText(trigger: string | undefined, collaborator = false): string {
  switch (trigger) {
    case "fixes":
      return "Started by itself: 3 or more fixes were waiting";
    case "weekly":
      return "Started by itself: the weekly check found a test that broke";
    case "drift":
      return "Started by itself: it was doing worse on real runs";
    case "tidy":
      return "Started by itself: a rule nobody needed for 90 days";
    case "editor":
      return "Started by a co-editor";
    case "collaborator":
      return "Started by a collaborator";
    case "token":
      return collaborator ? "Started from the owner's AI tool" : "Started from your AI tool";
    default:
      return collaborator ? "Started by the owner" : "Started by you";
  }
}

export interface ImprovePanelViewProps {
  /** null while loading */
  latest: LatestImprovement | null;
  /** the sentence as the owner is editing it */
  sentence: string;
  busy: boolean;
  error: string | null;
  onSentence: (s: string) => void;
  onStart: () => void;
  /** `acceptWarnings`: Approve anyway, accepting the gate's warnings */
  onApprove: (acceptWarnings?: boolean) => void;
  onRetry: () => void;
  onDiscard: (reason: string) => void;
  /** an AI employee: the copy names it (it is never built or deployed) */
  employee?: boolean;
  /** the agent, for its builder chat ("Open the builder" on a builder request) */
  projectId?: string;
  /** the reader isn't the owner (a co-editor or an outside collaborator) */
  collaborator?: boolean;
  /** the reader is a co-editor: they approve, like the owner (an outside collaborator can't) */
  editor?: boolean;
}

/** What started an improvement the agent started by itself, or a collaborator (nothing for the
 *  owner's own). */
function ByItself({ imp, collaborator = false }: { imp: Improvement; collaborator?: boolean }) {
  // the owner's own needs no line for the owner; a collaborator is told it was the owner's
  if (!imp.trigger || (imp.trigger === "owner" && !collaborator)) return null;
  return <p className="text-[13px] text-muted">{triggerText(imp.trigger, collaborator)}</p>;
}

function Review({ imp, p }: { imp: Improvement; p: ImprovePanelViewProps }) {
  const warnings = imp.canApprove ? warningsOf(imp.scorecard) : [];
  // only an outside collaborator can't approve: the owner and co-editors put it live
  const outside = !!p.collaborator && !p.editor;
  return (
    <div aria-label="Proposal" role="region" className="flex flex-col gap-4 rounded-card border border-border bg-surface p-4">
      <div className="flex flex-wrap items-baseline justify-between gap-2">
        <h3 className="text-[15px] font-semibold text-text">A proposal is waiting for you</h3>
        <p className="font-mono text-[13px] text-text">{compareText(imp)}</p>
      </div>
      <ByItself imp={imp} collaborator={p.collaborator} />
      <div className="flex flex-col gap-1">
        <label htmlFor="imp-sentence" className="text-[13px] text-muted">
          {`What changes in the ${subject(!!p.employee)}'s behaviour`}
        </label>
        <input
          id="imp-sentence"
          maxLength={MAX_SENTENCE}
          value={p.sentence}
          onChange={(e) => p.onSentence(e.target.value)}
          className="rounded-input border border-border bg-bg px-3 py-2 text-[15px] text-text"
        />
      </div>
      <div className="flex flex-col gap-2">
        <p className="text-xs font-medium tracking-[0.08em] text-muted uppercase">Learned rules</p>
        <Diff lines={imp.diff} />
      </div>
      {imp.scorecard ? <Scorecard card={imp.scorecard} /> : null}
      <Results imp={imp} />
      <FeedbackBehind imp={imp} collaborator={p.collaborator} />
      {warnings.length > 0 ? (
        <div role="status" className="flex flex-col gap-1 rounded-input border border-border bg-surface-muted px-3 py-2 text-[13px] text-text">
          <p className="font-medium">This change has warnings:</p>
          <ul aria-label="Warnings" className="list-disc pl-5">
            {warnings.map((w) => (
              <li key={w}>{w}</li>
            ))}
          </ul>
        </div>
      ) : null}
      {imp.askReason ? (
        <p role="note" className="rounded-input border border-border bg-surface-muted px-3 py-2 text-[13px] text-text">
          {imp.askReason}
        </p>
      ) : null}
      <div className="flex flex-wrap items-center gap-2">
        {outside ? null : warnings.length > 0 ? (
          <Button disabled={p.busy} onClick={() => p.onApprove(true)}>
            Approve anyway
          </Button>
        ) : (
          <Button disabled={p.busy || !imp.canApprove} onClick={() => p.onApprove()}>
            Approve
          </Button>
        )}
        {imp.canRetry ? (
          <Button variant="secondary" disabled={p.busy} onClick={p.onRetry}>
            Try again
          </Button>
        ) : null}
        <DiscardBox disabled={p.busy} onDiscard={p.onDiscard} />
      </div>
      {outside ? (
        <p className="text-[13px] text-muted">{OWNER_APPROVES}</p>
      ) : !imp.canApprove && imp.approveBlocked ? (
        <p className="text-[13px] text-danger">{imp.approveBlocked}</p>
      ) : null}
    </div>
  );
}

/** Improve, its progress, and the proposal to review: drawn from its state. */
export function ImprovePanelView(p: ImprovePanelViewProps) {
  const imp = p.latest?.improvement ?? null;
  const open = imp !== null && (imp.status === "running" || imp.status === "review");
  return (
    <div className="flex flex-col gap-3">
      {!open ? (
        <>
          <div className="flex flex-wrap items-center gap-3">
            <Button disabled={p.busy || p.latest === null} onClick={p.onStart}>
              Improve
            </Button>
            <p className="min-w-0 flex-1 basis-56 text-[13px] text-muted">
              {`Zerolag rewrites the ${subject(!!p.employee)}'s learned rules from the fixes in your feedback and checks them on your saved tests. Nothing changes until you approve.`}
            </p>
          </div>
          <SuggestBanner latest={p.latest} employee={p.employee} />
        </>
      ) : null}
      {p.error ? (
        <p role="alert" className="text-[13px] text-danger">
          {p.error}
        </p>
      ) : null}
      {imp?.status === "running" ? (
        <div role="status" className="flex flex-col gap-1 rounded-card border border-border bg-surface p-4">
          <p className="text-[15px] text-text">{imp.stage ?? "Starting…"}</p>
          <p className="text-[13px] text-muted">{`Attempt ${imp.attempt} of ${imp.maxAttempts}`}</p>
          <ByItself imp={imp} />
        </div>
      ) : imp?.status === "review" ? (
        <Review imp={imp} p={p} />
      ) : imp?.status === "failed" ? (
        <div className="flex flex-col gap-3 rounded-card border border-border bg-surface p-4">
          <p role="alert" className="text-[15px] text-danger">
            {imp.error ?? "The improvement couldn't finish."}
          </p>
          {imp.builderRequest && p.projectId ? (
            <div role="region" aria-label="Builder request" className="flex flex-col gap-2 rounded-input border border-border bg-surface-muted px-3 py-2">
              <p className="text-[13px] text-muted">Learned rules can&apos;t fix this. The improver says:</p>
              <p className="text-[13px] text-text">{imp.builderRequest}</p>
              {p.employee ? (
                <div>
                  <Link href={builderAskHref(p.projectId, imp.builderRequest)} className={buttonVariants({ size: "sm" })}>
                    Open the builder
                  </Link>
                </div>
              ) : (
                <div className="flex flex-wrap items-center gap-2">
                  <Button
                    size="sm"
                    variant="secondary"
                    onClick={() =>
                      void copyBuilderRequest(imp.builderRequest ?? "").then(
                        () => toast("Request copied."),
                        () => toast("Zerolag couldn't copy it — select the text instead."),
                      )
                    }
                  >
                    Copy request
                  </Button>
                  <p className="text-[13px] text-muted">{BUILT_PLAN_LATER}</p>
                </div>
              )}
            </div>
          ) : null}
          <div className="flex flex-wrap items-center gap-2">
            {imp.canRetry ? (
              <Button variant="secondary" disabled={p.busy} onClick={p.onRetry}>
                Try again
              </Button>
            ) : null}
            <DiscardBox disabled={p.busy} onDiscard={p.onDiscard} />
          </div>
        </div>
      ) : null}
    </div>
  );
}

/** Improve for one agent: start, follow, review, approve, retry or discard. */
export function ImprovePanel({
  projectId,
  current,
  onChanges,
  employee = false,
  collaborator = false,
  editor = false,
}: {
  projectId: string;
  /** the agent's current version from the Changes list; undefined while it loads */
  current?: number | null;
  onChanges: (c: Changes) => void;
  /** an AI employee: approve never deploys, and the copy names it */
  employee?: boolean;
  /** the reader isn't the owner */
  collaborator?: boolean;
  /** the reader is a co-editor: Approve stays */
  editor?: boolean;
}) {
  const [latest, setLatest] = useState<LatestImprovement | null>(null);
  const [edit, setEdit] = useState<{ key: string; text: string } | null>(null);
  const [busy, setBusy] = useState(false);
  const [error, setError] = useState<string | null>(null);

  const imp = latest?.improvement ?? null;
  const key = imp ? `${imp.id}:${imp.attempt}:${imp.status}` : "";
  const sentence = edit?.key === key ? edit.text : (imp?.sentence ?? "");
  const running = imp?.status === "running";

  const reload = useCallback(() => getLatestImprovement(projectId).then(setLatest, () => {}), [projectId]);
  const [versionChanged] = useState(versionWatcher);

  useEffect(() => {
    if (versionChanged(current)) void reload();
  }, [current, versionChanged, reload]);

  useEffect(() => {
    let on = true;
    getLatestImprovement(projectId).then(
      (l) => on && setLatest(l),
      (e) => {
        if (!on) return;
        setLatest({ improvement: null, waitingFixes: 0, suggest: false });
        setError(errorMessage(e, "Zerolag couldn't load the improvements — try again."));
      },
    );
    return () => {
      on = false;
    };
  }, [projectId]);

  // poll while it runs; stop when it ends or the tab closes
  useEffect(() => {
    if (!running) return;
    let on = true;
    void followImprovement({
      get: () => getLatestImprovement(projectId),
      onLatest: setLatest,
      onError: setError,
      isLive: () => on,
    });
    return () => {
      on = false;
    };
  }, [running, projectId]);

  // a refusal shows the state as it now is (a stale proposal is closed by the server)
  function act(call: () => Promise<Improvement | null>, fallback: string) {
    return runAction({
      call,
      fallback,
      setBusy,
      setError,
      onImprovement: (next) => setLatest((l) => ({ improvement: next, waitingFixes: l?.waitingFixes ?? 0, suggest: false })),
      reload,
    });
  }

  return (
    <ImprovePanelView
      employee={employee}
      collaborator={collaborator}
      editor={editor}
      projectId={projectId}
      latest={latest}
      sentence={sentence}
      busy={busy}
      error={error}
      onSentence={(text) => setEdit({ key, text })}
      onStart={() => void act(() => startImprovement(projectId), "Zerolag couldn't start the improvement — try again.")}
      onRetry={() => imp && void act(() => retryImprovement(projectId, imp.id), "Zerolag couldn't try again — try once more.")}
      onDiscard={(reason) => imp && void act(() => discardImprovement(projectId, imp.id, reason || undefined), "Zerolag couldn't discard it — try again.")}
      onApprove={(acceptWarnings) =>
        imp &&
        void act(
          () =>
            approveAndRefresh(
              () =>
                approveWith(approveImprovement, projectId, imp, sentence, acceptWarnings).then((c) => {
                  if (c.notice) toast(c.notice); // an AI employee's shadow or canary starts
                  return c;
                }),
              () => getChanges(projectId),
              onChanges,
            ),
          "Zerolag couldn't approve it — try again.",
        )
      }
    />
  );
}
