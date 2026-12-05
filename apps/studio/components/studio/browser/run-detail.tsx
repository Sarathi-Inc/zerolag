"use client";

import { useCallback, useEffect, useState } from "react";
import { ArrowLeft, TriangleAlert } from "lucide-react";
import { errorMessage } from "@/lib/api";
import {
  POLL_EVERY_MS,
  TAKE_OVER_TEXT,
  duration,
  getRun,
  isActive,
  resultText,
  resumeRun,
  safeFrameUrl,
  showLiveView,
  showTakeover,
  stepsText,
  stopRun,
  type BrowserRunDetail,
} from "@/lib/browser";
import { Button } from "@/components/ui/button";
import { ApprovalCard } from "@/components/studio/approvals/approval-card";
import { RunChip } from "./run-chip";

/** The live view, framed. Browserbase's embed asks for allow-scripts and allow-same-origin. */
export function LiveFrame({ url }: { url: string }) {
  const src = safeFrameUrl(url);
  if (!src) return null;
  return (
    <iframe
      title="Live view of the browser"
      src={src}
      sandbox="allow-scripts allow-same-origin"
      allow="clipboard-read; clipboard-write"
      referrerPolicy="no-referrer"
      className="h-[480px] w-full rounded-card border border-border bg-surface"
    />
  );
}

export function TakeoverBanner({
  busy,
  onDone,
  onStop,
}: {
  busy: boolean;
  onDone: () => void;
  onStop: () => void;
}) {
  return (
    <div role="alert" className="flex flex-wrap items-center gap-3 rounded-card border border-border bg-surface-muted p-4">
      <TriangleAlert className="size-5 text-warning" aria-hidden="true" />
      <p className="min-w-0 flex-1 text-[15px] font-medium text-text">{TAKE_OVER_TEXT}</p>
      <Button onClick={onDone} disabled={busy}>
        I&apos;m done
      </Button>
      <Button variant="secondary" onClick={onStop} disabled={busy}>
        Stop
      </Button>
    </div>
  );
}

export function RunDetail({ id, onBack, embedded = false }: { id: string; onBack: () => void; embedded?: boolean }) {
  const [run, setRun] = useState<BrowserRunDetail | null>(null);
  const [error, setError] = useState<string | null>(null);
  const [busy, setBusy] = useState(false);

  const load = useCallback(async () => {
    try {
      setRun(await getRun(id));
      setError(null);
    } catch (e) {
      setError(errorMessage(e));
    }
  }, [id]);

  useEffect(() => {
    let live = true;
    getRun(id).then(
      (r) => live && setRun(r),
      (e) => live && setError(errorMessage(e)),
    );
    return () => {
      live = false;
    };
  }, [id]);

  const active = run ? isActive(run.status) : false;
  useEffect(() => {
    if (!active) return;
    const t = window.setInterval(() => void load(), POLL_EVERY_MS);
    return () => window.clearInterval(t);
  }, [active, load]);

  async function act(fn: (id: string) => Promise<BrowserRunDetail>) {
    setBusy(true);
    try {
      setRun(await fn(id));
      setError(null);
    } catch (e) {
      setError(errorMessage(e));
    } finally {
      setBusy(false);
    }
  }

  const result = run ? resultText(run.result) : null;
  return (
    <section aria-label="Browser job" className="flex flex-col gap-4">
      {embedded ? null : (
        <div>
          <Button variant="tertiary" onClick={onBack}>
            <ArrowLeft aria-hidden="true" /> All browser jobs
          </Button>
        </div>
      )}
      {error ? (
        <p role="alert" className="text-[13px] text-danger">
          {error}
        </p>
      ) : null}
      {!run ? (
        <p role="status" className="text-[13px] text-muted">
          Loading…
        </p>
      ) : (
        <>
          <header className="flex flex-wrap items-start justify-between gap-2">
            <div className="min-w-0">
              <h2 className="text-xl font-semibold break-words text-text">{run.goal}</h2>
              <p className="mt-0.5 text-[13px] text-muted">
                {run.agent} · {stepsText(run.steps)} · {duration(run)}
              </p>
            </div>
            <RunChip status={run.status} />
          </header>
          {showTakeover(run) ? (
            <TakeoverBanner busy={busy} onDone={() => void act(resumeRun)} onStop={() => void act(stopRun)} />
          ) : null}
          {showLiveView(run) && run.live_view_url ? <LiveFrame url={run.live_view_url} /> : null}
          {run.status === "waiting_approval" && run.approval_id ? <ApprovalCard id={run.approval_id} compact /> : null}
          {run.status === "running" ? (
            <div>
              <Button variant="secondary" onClick={() => void act(stopRun)} disabled={busy}>
                Stop
              </Button>
            </div>
          ) : null}
          {run.error ? <p className="text-[13px] text-danger">{run.error}</p> : null}
          {result ? (
            <div className="rounded-card border border-border bg-surface p-4">
              <h3 className="text-[15px] font-semibold text-text">Result</h3>
              <p className="mt-2 text-[15px] break-words whitespace-pre-wrap text-text">{result}</p>
            </div>
          ) : null}
        </>
      )}
    </section>
  );
}
