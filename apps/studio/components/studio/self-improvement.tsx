"use client";

import { useCallback, useEffect, useState } from "react";
import { errorMessage } from "@/lib/api";
import {
  getAutonomy,
  getSelfImprovement,
  preparePools,
  resumeAutonomy,
  setAutonomyMode,
  setSelfImprovementPaused,
  type Autonomy,
  type AutonomyMode,
  type SelfImprovementSwitch,
} from "@/lib/data";
import { useRefreshAgent } from "@/components/studio/agent-context";
import { CHANGES_EVENT } from "@/components/studio/project-changes";
import { ReleaseWatchPanel, undoRelease } from "@/components/studio/release-watch";
import { Button } from "@/components/ui/button";
import { RadioGroup, RadioGroupItem } from "@/components/ui/radio-group";
import { Switch } from "@/components/ui/switch";

export const POOLS_POLL_MS = 3000;

export const NOT_AVAILABLE = "Long-running agents don't improve themselves yet.";

export const MODES: { value: AutonomyMode; label: string; body: string }[] = [
  { value: "earned", label: "Earned", body: "Starts by suggesting changes. After 3 clean releases it can release small changes by itself." },
  { value: "suggest", label: "Suggest only", body: "Always asks before releasing a change." },
  { value: "off", label: "Off", body: "Doesn't improve itself." },
];

const count = (n: number, one: string, many: string) => `${n} ${n === 1 ? one : many}`;

/** Where the agent stands: suggesting (with its clean releases so far) or releasing by itself. */
export function standingText(a: Pick<Autonomy, "standing" | "cleanReleases" | "needed">): string {
  if (a.standing === "automatic") return "Automatic · releases proven changes by itself";
  return `Suggest · ${Math.min(a.cleanReleases, a.needed.cleanReleases)} of ${a.needed.cleanReleases} clean releases`;
}

/** What it still needs before it may release by itself; null when it has it all. */
export function missingText(a: Pick<Autonomy, "needed" | "have">): string | null {
  const parts: string[] = [];
  const ratings = a.needed.anchors - a.have.anchors;
  if (ratings > 0) parts.push(`${count(ratings, "more rating", "more ratings")} from you`);
  const core = a.needed.core - a.have.core;
  if (core > 0) parts.push(count(core, "more core test", "more core tests"));
  const hidden = a.needed.hidden - a.have.hidden;
  if (hidden > 0) parts.push(count(hidden, "more hidden test", "more hidden tests"));
  return parts.length ? `Needs ${parts.join(", ")} before it can release by itself.` : null;
}

/** The budget for improving by itself, with today's automatic improvements. */
export const budgetText = (n: number) =>
  `Self-improvement spends at most a quarter of your daily cap. ${count(n, "automatic improvement", "automatic improvements")} today.`;

/** Set the mode: busy until it answers; the answer replaces the state, a refusal shows its sentence. */
export async function changeMode(opts: {
  put: () => Promise<Autonomy>;
  setData: (a: Autonomy) => void;
  setError: (e: string | null) => void;
  setBusy: (b: boolean) => void;
}): Promise<void> {
  opts.setBusy(true);
  opts.setError(null);
  try {
    opts.setData(await opts.put());
  } catch (e) {
    opts.setError(errorMessage(e, "Zerolag couldn't change the setting — try again."));
  } finally {
    opts.setBusy(false);
  }
}

export interface SelfImprovementViewProps {
  /** null while loading */
  data: Autonomy | null;
  busy: boolean;
  error: string | null;
  onMode: (mode: AutonomyMode) => void;
  /** write the tests again after a failure */
  onRetry: () => void;
  /** go back to the version before the watched release */
  onUndo?: () => Promise<void>;
  /** turn self-improvement back on after the pause after rollbacks */
  onResume?: () => void;
}

function Pools({ data, busy, onRetry }: { data: Autonomy; busy: boolean; onRetry: () => void }) {
  if (data.poolsStatus === "generating")
    return (
      <p role="status" className="text-[13px] text-muted">
        Writing tests for this agent…
      </p>
    );
  if (data.poolsStatus === "failed")
    return (
      <div className="flex flex-wrap items-center gap-3">
        <p role="alert" className="min-w-0 flex-1 basis-56 text-[13px] text-danger">
          {data.poolsError ?? "Writing tests for this agent didn't finish. Try again."}
        </p>
        <Button size="sm" variant="secondary" disabled={busy} onClick={onRetry}>
          Try again
        </Button>
      </div>
    );
  if (data.coreTests.length === 0) return null;
  return (
    <div className="flex flex-col gap-2">
      <h3 id="core-h" className="text-[15px] font-semibold text-text">{`Always checked on these ${data.coreTests.length} things`}</h3>
      <ul aria-labelledby="core-h" className="divide-y divide-border rounded-card border border-border">
        {data.coreTests.map((t) => (
          <li key={t.id} className="truncate px-3 py-2 text-[13px] text-text">
            {t.input || "(empty input)"}
          </li>
        ))}
      </ul>
    </div>
  );
}

/** The agent's self-improvement setting, its standing, and the tests it is always checked on. */
export function SelfImprovementView(p: SelfImprovementViewProps) {
  const d = p.data;
  const missing = d && d.mode === "earned" && d.standing === "suggest" ? missingText(d) : null;
  return (
    <section aria-labelledby="self-h" className="flex flex-col gap-4">
      <h2 id="self-h" className="text-xl font-semibold text-text">
        Self-improvement
      </h2>
      {d ? (
        <ReleaseWatchPanel
          watch={d.watch ?? null}
          paused={!!d.pausedAfterRollbacks}
          busy={p.busy}
          onUndo={p.onUndo ?? (async () => {})}
          onResume={p.onResume ?? (() => {})}
        />
      ) : null}
      {!d ? (
        p.error ? (
          <p role="alert" className="text-[13px] text-danger">
            {p.error}
          </p>
        ) : (
          <p role="status" className="text-[15px] text-muted">
            Loading…
          </p>
        )
      ) : !d.available ? (
        <p className="text-[15px] text-muted">{NOT_AVAILABLE}</p>
      ) : (
        <>
          <RadioGroup aria-labelledby="self-h" value={d.mode} disabled={p.busy} onValueChange={(v) => p.onMode(v as AutonomyMode)} className="gap-3">
            {MODES.map((m) => (
              <div key={m.value} className="flex items-start gap-3">
                <RadioGroupItem id={`mode-${m.value}`} value={m.value} aria-describedby={`mode-${m.value}-d`} className="mt-1" />
                <div className="min-w-0">
                  <label htmlFor={`mode-${m.value}`} className="text-[15px] font-medium text-text">
                    {m.label}
                  </label>
                  <p id={`mode-${m.value}-d`} className="text-[13px] text-muted">
                    {m.body}
                  </p>
                </div>
              </div>
            ))}
          </RadioGroup>
          {p.error ? (
            <p role="alert" className="text-[13px] text-danger">
              {p.error}
            </p>
          ) : null}
          {d.mode !== "off" ? (
            <div className="flex flex-col gap-1">
              <p className="text-[15px] text-text">{standingText(d)}</p>
              {missing ? <p className="text-[13px] text-muted">{missing}</p> : null}
              <p className="text-[13px] text-muted">{budgetText(d.automaticToday ?? 0)}</p>
            </div>
          ) : null}
          <Pools data={d} busy={p.busy} onRetry={p.onRetry} />
        </>
      )}
    </section>
  );
}

/** Self-improvement for one agent: load, change the mode, follow test writing, try it again. */
export function SelfImprovement({ projectId }: { projectId: string }) {
  const [data, setData] = useState<Autonomy | null>(null);
  const [busy, setBusy] = useState(false);
  const [error, setError] = useState<string | null>(null);

  const load = useCallback(() => getAutonomy(projectId), [projectId]);

  useEffect(() => {
    let on = true;
    load().then(
      (a) => on && setData(a),
      (e) => on && setError(errorMessage(e, "Zerolag couldn't load the self-improvement setting — try again.")),
    );
    return () => {
      on = false;
    };
  }, [load]);

  // while its tests are being written, check again every few seconds
  const generating = data?.poolsStatus === "generating";
  useEffect(() => {
    if (!generating) return;
    let on = true;
    const timer = setInterval(() => {
      load().then(
        (a) => on && setData(a),
        () => {},
      );
    }, POOLS_POLL_MS);
    return () => {
      on = false;
      clearInterval(timer);
    };
  }, [generating, load]);

  async function retry() {
    setBusy(true);
    setError(null);
    try {
      await preparePools(projectId);
      setData(await load());
    } catch (e) {
      setError(errorMessage(e, "Zerolag couldn't start writing tests — try again."));
    } finally {
      setBusy(false);
    }
  }

  const refreshAgent = useRefreshAgent();

  // Undo: back to the version before the watched release (the same revert as Go back)
  async function undo() {
    const watch = data?.watch;
    if (!watch) return;
    setBusy(true);
    setError(null);
    try {
      await undoRelease(projectId, watch);
      window.dispatchEvent(new Event(CHANGES_EVENT));
      void refreshAgent().catch(() => {});
    } catch (e) {
      setError(errorMessage(e, "Zerolag couldn't go back — try again."));
    } finally {
      setData(await load().catch(() => data));
      setBusy(false);
    }
  }

  return (
    <SelfImprovementView
      data={data}
      busy={busy}
      error={error}
      onMode={(mode) => void changeMode({ put: () => setAutonomyMode(projectId, mode), setData, setError, setBusy })}
      onRetry={() => void retry()}
      onUndo={undo}
      onResume={() => void changeMode({ put: () => resumeAutonomy(projectId), setData, setError, setBusy })}
    />
  );
}

export const PAUSE_BODY = "Agents stop improving by themselves. Watching and rolling back keep running.";
export const NO_EMAIL = "Email isn't set up on this Zerolag, so notices appear only here.";

export interface PauseSwitchViewProps {
  /** null while loading */
  data: SelfImprovementSwitch | null;
  busy: boolean;
  error: string | null;
  onChange: (paused: boolean) => void;
}

/** Settings: the account's switch that pauses every agent's self-improvement. */
export function PauseSwitchView({ data, busy, error, onChange }: PauseSwitchViewProps) {
  return (
    <div className="flex flex-col gap-3">
      <div className="flex items-start justify-between gap-4">
        <div className="min-w-0">
          <label htmlFor="pause-self" className="text-[15px] font-medium text-text">
            Pause self-improvement
          </label>
          <p id="pause-self-d" className="text-[13px] text-muted">
            {PAUSE_BODY}
          </p>
        </div>
        <Switch
          id="pause-self"
          aria-describedby="pause-self-d"
          checked={!!data?.paused}
          disabled={!data || busy}
          onCheckedChange={(v) => onChange(v === true)}
          className="mt-1"
        />
      </div>
      {error ? (
        <p role="alert" className="text-[13px] text-danger">
          {error}
        </p>
      ) : null}
      {data && !data.emailReady ? <p className="text-[13px] text-muted">{NO_EMAIL}</p> : null}
    </div>
  );
}

/** The switch, loaded and saved. */
export function PauseSwitch() {
  const [data, setData] = useState<SelfImprovementSwitch | null>(null);
  const [busy, setBusy] = useState(false);
  const [error, setError] = useState<string | null>(null);

  useEffect(() => {
    let on = true;
    getSelfImprovement().then(
      (d) => on && setData(d),
      (e) => on && setError(errorMessage(e, "Zerolag couldn't load this setting — try again.")),
    );
    return () => {
      on = false;
    };
  }, []);

  async function change(paused: boolean) {
    setBusy(true);
    setError(null);
    try {
      setData(await setSelfImprovementPaused(paused));
    } catch (e) {
      setError(errorMessage(e, "Zerolag couldn't change the setting — try again."));
    } finally {
      setBusy(false);
    }
  }

  return <PauseSwitchView data={data} busy={busy} error={error} onChange={(p) => void change(p)} />;
}
