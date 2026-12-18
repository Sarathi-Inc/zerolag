"use client";

import { useCallback, useEffect, useRef, useState } from "react";
import { ApiError, errorMessage } from "@/lib/api";
import {
  addCase,
  getCaseRun,
  getLatestCaseRun,
  listSavedCases,
  removeCase,
  startCaseRun,
  updateCase,
  type AgentVersion,
  type CasePool,
  type CaseRun,
  type SavedCase,
} from "@/lib/data";
import { Button } from "@/components/ui/button";
import { ConfirmDialog } from "@/components/studio/confirm-dialog";

export const RUN_POLL_MS = 2000;

/** What a new case starts as in the editor. */
export const NEW_CASE = JSON.stringify(
  { example: 0, input: "", checks: [{ kind: "contains", value: "" }] },
  null,
  2,
);

/** The case's input in a line: the last message of a conversation, cut short. */
export function inputPreview(c: { input?: unknown }): string {
  const i = c.input;
  let text = "";
  if (typeof i === "string") text = i;
  else if (Array.isArray(i) && i.length) text = String((i[i.length - 1] as { content?: unknown })?.content ?? "");
  return text.length > 100 ? `${text.slice(0, 100)}…` : text;
}

/** A result row of one of the owner's tests a collaborator can't see (pass or fail only). */
export const HIDDEN_CASE = "One of the owner's tests";

/** Under a collaborator's saved tests: how many of the owner's aren't shown. */
export const hiddenNote = (n: number) => `${n} of the owner's tests ${n === 1 ? "isn't" : "aren't"} shown.`;

/** The kinds of checks a case makes, in plain words. */
export function checksSummary(c: Record<string, unknown>): string {
  const checks = Array.isArray(c.checks) ? (c.checks as { kind?: string }[]) : [];
  if (checks.length === 0) return "No checks";
  return `${checks.length} ${checks.length === 1 ? "check" : "checks"}: ${checks.map((k) => (k.kind ?? "?").replace(/_/g, " ")).join(", ")}`;
}

export type PoolFilter = "all" | CasePool;

/** Each pool's label in the saved tests. */
/** Where a saved test came from, in words ("a collaborator" for someone the agent is shared with).
 *  `collaborator`: the reader is one, so the owner's own tests read "the owner". */
export const caseSourceText = (source: string, collaborator = false) =>
  source === "collaborator"
    ? "a collaborator"
    : source === "token"
      ? collaborator
        ? "the owner's AI tool"
        : "your AI tool"
      : source === "owner" && collaborator
        ? "the owner"
        : source;

export const POOL_LABEL: Record<CasePool, string> = { learn: "Learn", hidden: "Hidden", core: "Core" };

export const HIDDEN_NOTE = "The improver never sees this test.";

/** The cases in a pool ("all": every case); an older case without a pool is a Learn case. */
export function casesInPool(cases: SavedCase[], pool: PoolFilter): SavedCase[] {
  return pool === "all" ? cases : cases.filter((c) => (c.pool ?? "learn") === pool);
}

/** The confirmation before a saved case is removed. */
export const REMOVE_QUESTION = "Remove this saved test case? It can't be restored.";

/** The agent's newest run, or null when it has none (or it can't be read: the section still works). */
export async function loadLatestRun(get: () => Promise<CaseRun>): Promise<CaseRun | null> {
  try {
    return await get();
  } catch {
    return null;
  }
}

export const MAX_POLL_FAILURES = 30;

/** The saved cases the current version is known to fail: those that failed in a finished run on it. */
export function knownFailing(run: CaseRun | null, current: number | null): Set<string> {
  if (!run || run.status !== "done" || current === null || run.version !== current) return new Set();
  return new Set(run.results.filter((r) => !r.passed && r.caseId).map((r) => r.caseId as string));
}

/**
 * Follow a run until it ends. Stops with a plain message on a 4xx, or after too many failures in a
 * row (5xx or network), so the caller can free the Run button.
 */
export async function followRun(opts: {
  get: () => Promise<CaseRun>;
  onRun: (r: CaseRun) => void;
  onStop: (message: string | null) => void;
  isLive: () => boolean;
  sleep?: (ms: number) => Promise<void>;
}): Promise<void> {
  const sleep = opts.sleep ?? ((ms) => new Promise<void>((r) => setTimeout(r, ms)));
  let failures = 0;
  for (;;) {
    await sleep(RUN_POLL_MS);
    if (!opts.isLive()) return;
    try {
      const r = await opts.get();
      if (!opts.isLive()) return;
      failures = 0;
      opts.onRun(r);
      if (r.status !== "running") return opts.onStop(null);
    } catch (e) {
      if (!opts.isLive()) return;
      if (e instanceof ApiError && e.status >= 400 && e.status < 500) return opts.onStop(e.detail);
      if (++failures >= MAX_POLL_FAILURES) return opts.onStop("Zerolag lost track of the test run. Try running it again.");
    }
  }
}

export interface Editor {
  /** null while adding a new case */
  caseId: string | null;
  text: string;
  error: string | null;
}

export interface SavedTestsViewProps {
  /** null while loading */
  cases: SavedCase[] | null;
  /** a plain sentence instead of the section (the agent can't have saved tests, or loading failed) */
  unavailable: string | null;
  editor: Editor | null;
  error: string | null;
  versions: AgentVersion[];
  runVersion: number | null;
  run: CaseRun | null;
  running: boolean;
  /** ids of the cases the current version fails, tagged `Known failing` */
  knownFailing?: Set<string>;
  onAdd: () => void;
  onEdit: (c: SavedCase) => void;
  onRemove: (c: SavedCase) => void;
  onEditorText: (t: string) => void;
  onSave: () => void;
  onCancel: () => void;
  onRunVersion: (n: number) => void;
  onRun: () => void;
  /** an AI employee: its saved tests come from feedback, not builds */
  employee?: boolean;
  /** the reader is a collaborator (who-did-what reads from their side) */
  collaborator?: boolean;
  /** which pool is shown (default: all) */
  poolFilter?: PoolFilter;
  /** a collaborator on an AI employee: how many of the owner's tests aren't shown */
  hiddenCount?: number;
  onPoolFilter?: (pool: PoolFilter) => void;
}

function RunResults({ run }: { run: CaseRun }) {
  if (run.status === "running") return <p role="status" className="text-[13px] text-muted">Running v{run.version}…</p>;
  if (run.status === "failed")
    return (
      <p role="alert" className="text-[13px] text-danger">
        {run.error ?? "The test run couldn't finish."}
      </p>
    );
  return (
    <div className="flex flex-col gap-2">
      <p className="text-[15px] font-medium text-text">
        v{run.version}: {run.passed}/{run.total} passed
      </p>
      <ul aria-label="Test results" className="divide-y divide-border rounded-card border border-border bg-surface">
        {run.results.map((r) => (
          <li key={r.index} className="flex flex-col gap-1 p-3">
            <p className="text-[13px] text-text">
              <span className="mr-2 font-medium">{r.passed ? (r.flaky ? "Flaky" : "Pass") : "Fail"}</span>
              {r.hidden ? HIDDEN_CASE : inputPreview(r)}
            </p>
            {r.needs_documents ? <p className="text-[13px] text-muted">Needs the agent&apos;s documents to run.</p> : null}
            {(r.failures ?? []).map((f, i) => (
              <p key={i} className="text-[13px] text-danger">
                {f}
              </p>
            ))}
          </li>
        ))}
      </ul>
    </div>
  );
}

/** The saved tests section, drawn from its state (the container holds the state). */
export function SavedTestsView(p: SavedTestsViewProps) {
  const filter = p.poolFilter ?? "all";
  const shown = p.cases ? casesInPool(p.cases, filter) : [];
  return (
    <section aria-labelledby="saved-h" className="flex flex-col gap-4">
      <div>
        <h2 id="saved-h" className="text-xl font-semibold text-text">
          Saved tests
        </h2>
        <p className="mt-1 text-[13px] text-muted">
          Cases Zerolag checks any version against. Judge checks are graded by a small model and count toward your usage.
        </p>
      </div>
      {p.unavailable ? (
        <p role="status" className="text-[15px] text-muted">
          {p.unavailable}
        </p>
      ) : !p.cases ? (
        <p role="status" className="text-[15px] text-muted">
          Loading the saved tests…
        </p>
      ) : (
        <>
          {p.error ? (
            <p role="alert" className="text-[13px] text-danger">
              {p.error}
            </p>
          ) : null}
          {p.hiddenCount ? <p className="text-[13px] text-muted">{hiddenNote(p.hiddenCount)}</p> : null}
          {p.cases.length === 0 ? (
            <p className="text-[15px] text-muted">
              {p.employee
                ? "No saved tests yet. They come from your feedback on its answers, or add your own."
                : "No saved tests yet. They are copied from each ready build, or add your own."}
            </p>
          ) : (
            <>
            <div className="flex flex-wrap items-center gap-2">
              <label htmlFor="pool-filter" className="text-[13px] text-muted">
                Show
              </label>
              <select
                id="pool-filter"
                aria-label="Show tests from"
                value={filter}
                onChange={(e) => p.onPoolFilter?.(e.target.value as PoolFilter)}
                className="rounded-input border border-border bg-bg px-2 py-1.5 text-[13px] text-text"
              >
                <option value="all">All tests</option>
                <option value="learn">Learn</option>
                <option value="hidden">Hidden</option>
                <option value="core">Core</option>
              </select>
            </div>
            <ul aria-label="Saved tests" className="divide-y divide-border rounded-card border border-border bg-surface">
              {shown.map((c) => (
                <li key={c.id} className="flex flex-wrap items-start gap-3 p-4">
                  <div className="min-w-0 flex-1 basis-56">
                    <p className="text-[15px] text-text">
                      <span className="mr-2 rounded-full bg-surface-muted px-2 py-0.5 align-middle text-xs font-medium text-text">{POOL_LABEL[c.pool ?? "learn"]}</span>
                      {inputPreview(c.case) || "(empty input)"}
                      {p.knownFailing?.has(c.id) ? (
                        <span className="ml-2 rounded-full bg-danger/10 px-2 py-0.5 align-middle text-xs font-medium text-danger">Known failing</span>
                      ) : null}
                    </p>
                    <p className="text-[13px] text-muted">
                      {checksSummary(c.case)} · {caseSourceText(c.source, p.collaborator)}
                    </p>
                    {c.pool === "hidden" ? <p className="text-[13px] text-muted">{HIDDEN_NOTE}</p> : null}
                  </div>
                  <div className="flex shrink-0 gap-2">
                    <Button variant="secondary" onClick={() => p.onEdit(c)}>
                      Edit
                    </Button>
                    <Button variant="secondary" onClick={() => p.onRemove(c)}>
                      Remove
                    </Button>
                  </div>
                </li>
              ))}
            </ul>
            </>
          )}
          {p.editor ? (
            <div className="flex flex-col gap-2 rounded-card border border-border bg-surface p-4">
              <label htmlFor="case-json" className="text-[13px] font-medium text-text">
                {p.editor.caseId ? "Edit test case (JSON)" : "New test case (JSON)"}
              </label>
              <textarea
                id="case-json"
                value={p.editor.text}
                onChange={(e) => p.onEditorText(e.target.value)}
                rows={10}
                spellCheck={false}
                className="w-full rounded-input border border-border bg-bg p-2 font-mono text-[13px] text-text"
              />
              {p.editor.error ? (
                <p role="alert" className="text-[13px] text-danger">
                  {p.editor.error}
                </p>
              ) : null}
              <div className="flex gap-2">
                <Button onClick={p.onSave}>Save test</Button>
                <Button variant="secondary" onClick={p.onCancel}>
                  Cancel
                </Button>
              </div>
            </div>
          ) : (
            <div>
              <Button variant="secondary" onClick={p.onAdd}>
                Add a test
              </Button>
            </div>
          )}
          {p.versions.length > 0 ? (
            <div className="flex flex-wrap items-center gap-2">
              <label htmlFor="run-version" className="text-[13px] text-muted">
                Version
              </label>
              <select
                id="run-version"
                value={p.runVersion ?? ""}
                onChange={(e) => p.onRunVersion(Number(e.target.value))}
                className="rounded-input border border-border bg-bg px-2 py-1.5 text-[13px] text-text"
              >
                {p.versions.map((v) => (
                  <option key={v.number} value={v.number}>
                    v{v.number}
                  </option>
                ))}
              </select>
              <Button disabled={p.running || p.runVersion === null || (p.cases?.length ?? 0) === 0} onClick={p.onRun}>
                {p.runVersion !== null ? `Run on v${p.runVersion}` : "Run"}
              </Button>
            </div>
          ) : null}
          {p.run ? <RunResults run={p.run} /> : null}
        </>
      )}
    </section>
  );
}

/** Saved tests for one agent: list, add, edit, remove, and run on a chosen version. */
export function SavedTests({
  projectId,
  versions,
  current,
  employee = false,
  collaborator = false,
}: {
  projectId: string;
  versions: AgentVersion[];
  current: number | null;
  employee?: boolean;
  collaborator?: boolean;
}) {
  const [cases, setCases] = useState<SavedCase[] | null>(null);
  const [unavailable, setUnavailable] = useState<string | null>(null);
  const [editor, setEditor] = useState<Editor | null>(null);
  const [error, setError] = useState<string | null>(null);
  const [picked, setPicked] = useState<number | null>(null);
  const [run, setRun] = useState<CaseRun | null>(null);
  const [runId, setRunId] = useState<string | null>(null);
  const [removing, setRemoving] = useState<SavedCase | null>(null);
  const [poolFilter, setPoolFilter] = useState<PoolFilter>("all");
  const [hiddenCount, setHiddenCount] = useState(0);
  const live = useRef(true);
  const show = useCallback((r: { cases: SavedCase[]; hiddenCount: number }) => {
    setCases(r.cases);
    setHiddenCount(r.hiddenCount);
  }, []);

  const runVersion = picked ?? current ?? versions[0]?.number ?? null;

  const reload = useCallback(async () => {
    try {
      const next = await listSavedCases(projectId);
      if (live.current) show(next);
    } catch (e) {
      if (!live.current) return;
      // a 409 here is the agent kind (or key) sentence: show it in place of the section
      setUnavailable(errorMessage(e, "Can't load the saved tests right now."));
    }
  }, [projectId, show]);

  useEffect(() => {
    live.current = true;
    listSavedCases(projectId).then(
      (next) => live.current && show(next),
      (e) => live.current && setUnavailable(errorMessage(e, "Can't load the saved tests right now.")),
    );
    // pick up the newest run: follow it when it is still going, else show its results
    void loadLatestRun(() => getLatestCaseRun(projectId)).then((latest) => {
      if (!live.current || !latest) return;
      setRun((prev) => prev ?? latest);
      if (latest.status === "running") setRunId((prev) => prev ?? latest.id);
    });
    return () => {
      live.current = false;
    };
  }, [projectId, show]);

  // follow a run until it is done or failed
  useEffect(() => {
    if (!runId) return;
    let on = true;
    void followRun({
      get: () => getCaseRun(projectId, runId),
      onRun: setRun,
      isLive: () => on,
      onStop: (message) => {
        setRunId(null);
        if (message) {
          setRun(null);
          setError(message);
        }
      },
    });
    return () => {
      on = false;
    };
  }, [runId, projectId]);

  async function save() {
    if (!editor) return;
    let parsed: unknown;
    try {
      parsed = JSON.parse(editor.text);
    } catch {
      setEditor({ ...editor, error: "That isn't valid JSON." });
      return;
    }
    try {
      if (editor.caseId) await updateCase(projectId, editor.caseId, parsed);
      else await addCase(projectId, parsed);
      setEditor(null);
      setError(null);
      await reload();
    } catch (e) {
      setEditor({ ...editor, error: errorMessage(e, "Zerolag couldn't save that test — try again.") });
    }
  }

  async function remove(c: SavedCase) {
    setError(null);
    try {
      await removeCase(projectId, c.id);
      await reload();
    } catch (e) {
      setError(errorMessage(e, "Zerolag couldn't remove that test — try again."));
    }
  }

  async function startRun() {
    if (runVersion === null) return;
    setError(null);
    setRun({ id: "", version: runVersion, status: "running", passed: 0, total: 0, results: [], error: null });
    try {
      setRunId((await startCaseRun(projectId, runVersion)).id);
    } catch (e) {
      setRun(null);
      setError(errorMessage(e, "Zerolag couldn't start the run — try again."));
    }
  }

  return (
    <>
      <SavedTestsView
        employee={employee}
        collaborator={collaborator}
        poolFilter={poolFilter}
        onPoolFilter={setPoolFilter}
        hiddenCount={hiddenCount}
        cases={cases}
        unavailable={unavailable}
        editor={editor}
        error={error}
        versions={versions}
        runVersion={runVersion}
        run={run}
        running={run?.status === "running"}
        knownFailing={knownFailing(run, current)}
        onAdd={() => setEditor({ caseId: null, text: NEW_CASE, error: null })}
        onEdit={(c) => setEditor({ caseId: c.id, text: JSON.stringify(c.case, null, 2), error: null })}
        onRemove={setRemoving}
        onEditorText={(t) => editor && setEditor({ ...editor, text: t })}
        onSave={() => void save()}
        onCancel={() => setEditor(null)}
        onRunVersion={setPicked}
        onRun={() => void startRun()}
      />
      <ConfirmDialog
        open={removing !== null}
        onOpenChange={(o) => !o && setRemoving(null)}
        title={REMOVE_QUESTION}
        description="Other saved tests and past versions are not affected."
        confirmLabel="Remove"
        destructive
        onConfirm={() => (removing ? remove(removing) : undefined)}
      />
    </>
  );
}
