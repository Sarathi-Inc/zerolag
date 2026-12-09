"use client";

import { useState } from "react";
import { ThumbsDown, ThumbsUp } from "lucide-react";
import { errorMessage } from "@/lib/api";
import { rateRun } from "@/lib/data";
import { Button } from "@/components/ui/button";
import { Textarea } from "@/components/ui/textarea";

export const CORRECTION_MAX = 2000;

export interface RateRunViewProps {
  open: boolean;
  text: string;
  busy: boolean;
  done: string | null;
  error: string | null;
  onUp: () => void;
  onDown: () => void;
  onText: (t: string) => void;
  onSend: () => void;
}

export function RateRunView(p: RateRunViewProps) {
  return (
    <div className="flex flex-col gap-2" data-testid="rate-run">
      <div className="flex items-center gap-1">
        <Button variant="tertiary" size="sm" aria-label="Good answer" disabled={p.busy} onClick={p.onUp}>
          <ThumbsUp aria-hidden="true" />
        </Button>
        <Button variant="tertiary" size="sm" aria-label="Bad answer" disabled={p.busy} onClick={p.onDown}>
          <ThumbsDown aria-hidden="true" />
        </Button>
        {p.done ? (
          <span role="status" className="text-xs text-muted">
            {p.done}
          </span>
        ) : null}
      </div>
      {p.open ? (
        <div className="flex flex-col gap-2">
          <label className="text-[13px] text-text" htmlFor="rate-correction">
            What should it have said?
          </label>
          <Textarea
            id="rate-correction"
            value={p.text}
            maxLength={CORRECTION_MAX}
            onChange={(e) => p.onText(e.target.value)}
            rows={3}
          />
          <div>
            <Button size="sm" disabled={p.busy} onClick={p.onSend}>
              Send
            </Button>
          </div>
        </div>
      ) : null}
      {p.error ? (
        <p role="alert" className="text-[13px] text-danger">
          {p.error}
        </p>
      ) : null}
    </div>
  );
}

/** Thumbs under an answer. A thumbs-down asks what it should have said; after sending it shows what became of it. */
export function RateRun({ projectId, runId, from }: { projectId: string; runId: string; from: "test" | "activity" }) {
  const [open, setOpen] = useState(false);
  const [text, setText] = useState("");
  const [busy, setBusy] = useState(false);
  const [done, setDone] = useState<string | null>(null);
  const [error, setError] = useState<string | null>(null);

  async function send(rating: "up" | "down") {
    setBusy(true);
    setError(null);
    try {
      const correction = rating === "down" ? text.trim() : "";
      const item = await rateRun(projectId, { runId, rating, ...(correction ? { correction } : {}), from });
      setDone(item.statusText);
      setOpen(false);
    } catch (e) {
      setError(errorMessage(e, "Couldn't send that — try again."));
    } finally {
      setBusy(false);
    }
  }

  return (
    <RateRunView
      open={open}
      text={text}
      busy={busy}
      done={done}
      error={error}
      onUp={() => {
        setOpen(false);
        void send("up");
      }}
      onDown={() => setOpen(true)}
      onText={setText}
      onSend={() => void send("down")}
    />
  );
}
