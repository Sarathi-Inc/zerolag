"use client";

import { useState } from "react";
import { ApiError, errorMessage } from "@/lib/api";
import { str } from "@/lib/assistant";
import { ALREADY_HANDLED, CLOSE_QUESTION, DECLINE_CARD_LABEL, approveMemory, rejectMemory, undoMemory } from "@/lib/memory";
import { Button } from "@/components/ui/button";

const doneWord = (approved: boolean, keep: boolean) =>
  keep ? (approved ? "Kept" : "Not kept") : approved ? "Approved" : "Rejected";

/** Approve or reject a waiting memory (a save, or a removal): shared by the chat and the Memory page. */
export function DecisionCard({
  memoryId,
  text,
  removal,
  was,
  closes,
  newer,
  fromDecline,
  onDone,
  keep = false,
  meta,
}: {
  memoryId: string;
  text: string;
  removal: boolean;
  /** The fact a waiting replacement would close, if any. */
  was?: string | null;
  /** A close suggestion: `text` is the older fact, `newer` the one that disagrees with it. */
  closes?: boolean;
  newer?: string | null;
  /** The memory came from a declined action. */
  fromDecline?: boolean;
  onDone?: () => void;
  /** The Memory page's words: Keep / Don't keep instead of Approve / Reject. */
  keep?: boolean;
  /** A small line under the text (the Memory page's kind and source). */
  meta?: string;
}) {
  const [state, setState] = useState<"open" | "busy" | "done" | typeof ALREADY_HANDLED>("open");
  const [approved, setApproved] = useState(false);
  const [error, setError] = useState<string | null>(null);
  async function decide(approve: boolean) {
    setState("busy");
    setError(null);
    try {
      await (approve ? approveMemory(memoryId) : rejectMemory(memoryId));
      setApproved(approve);
      setState("done");
      onDone?.();
    } catch (e) {
      if (e instanceof ApiError && (e.status === 404 || e.status === 409)) {
        setState(ALREADY_HANDLED);
        onDone?.();
      } else {
        setState("open");
        setError(errorMessage(e));
      }
    }
  }
  return (
    <div className="flex flex-col gap-2 rounded-card border border-border bg-surface p-4">
      {fromDecline ? <p className="text-[13px] font-medium text-muted">{DECLINE_CARD_LABEL}</p> : null}
      {closes ? (
        <>
          <p className="text-[13px] font-medium text-muted">{CLOSE_QUESTION}</p>
          <p className="text-[15px] break-words whitespace-pre-wrap text-text">
            <span className="text-[13px] text-muted">Older: </span>
            {text}
          </p>
          {newer ? (
            <p className="text-[15px] break-words whitespace-pre-wrap text-text">
              <span className="text-[13px] text-muted">Newer: </span>
              {newer}
            </p>
          ) : null}
        </>
      ) : (
        <>
          {fromDecline ? null : <p className="text-[13px] font-medium text-muted">{removal ? "Forget this?" : "Remember this?"}</p>}
          <p className="text-[15px] break-words whitespace-pre-wrap text-text">{text}</p>
        </>
      )}
      {was && !removal ? <p className="text-[13px] break-words text-muted">Replaces: {was}</p> : null}
      {meta ? <p className="text-xs text-muted">{meta}</p> : null}
      {state === "open" || state === "busy" ? (
        <div className="flex gap-2">
          <Button size="sm" disabled={state === "busy"} onClick={() => void decide(true)}>
            {keep ? "Keep" : "Approve"}
          </Button>
          <Button size="sm" variant="secondary" disabled={state === "busy"} onClick={() => void decide(false)}>
            {keep ? "Don't keep" : "Reject"}
          </Button>
        </div>
      ) : (
        <p role="status" className="text-[13px] text-muted">
          {state === "done" ? doneWord(approved, keep) : state}
        </p>
      )}
      {error ? (
        <p role="alert" className="text-[13px] text-danger">
          {error}
        </p>
      ) : null}
    </div>
  );
}

function Saved({ id, text, was }: { id: string; text: string; was: string }) {
  const [state, setState] = useState<"open" | "busy" | "undone" | "gone">("open");
  const [error, setError] = useState<string | null>(null);
  async function undo() {
    setState("busy");
    setError(null);
    try {
      await undoMemory(id);
      setState("undone");
    } catch (e) {
      const stale = e instanceof ApiError && (e.status === 404 || e.status === 409);
      setState(stale ? "gone" : "open");
      setError(errorMessage(e));
    }
  }
  return (
    <div className="flex flex-col gap-0.5 px-1">
      <div className="flex flex-wrap items-center gap-2 text-[15px] text-text">
        <span className="break-words">Noted: {text}</span>
        {state === "undone" ? (
          <span role="status" className="text-[13px] text-muted">
            Undone
          </span>
        ) : state === "gone" ? null : (
          <Button size="sm" variant="tertiary" disabled={state === "busy"} onClick={() => void undo()}>
            Undo
          </Button>
        )}
      </div>
      {was ? <p className="text-[13px] break-words text-muted">was: {was}</p> : null}
      {error ? (
        <p role="alert" className="text-[13px] text-danger">
          {error}
        </p>
      ) : null}
    </div>
  );
}

/** "Forgotten 1 memory." / "Forgotten 3 memories." (no fact text: it is gone from chat too). */
export function forgottenLine(count: number): string {
  const n = Number.isFinite(count) && count > 0 ? Math.floor(count) : 1;
  return n === 1 ? "Forgotten 1 memory." : `Forgotten ${n} memories.`;
}

/** A chat message of kind "memory": what was noted, forgotten, or is waiting for an answer. */
export function MemoryMessage({ body }: { body: Record<string, unknown> }) {
  const text = str(body.text);
  const id = str(body.memory_id);
  switch (body.action) {
    case "saved":
      return <Saved id={id} text={text} was={str(body.was)} />;
    case "forgotten":
      return <p className="px-1 text-[15px] text-text">{forgottenLine(Number(body.count))}</p>;
    case "deleted":
      // The memory was deleted; its text is gone from chat too.
      return <p className="px-1 text-[13px] text-muted">Memory deleted.</p>;
    case "waiting":
    case "removal_waiting":
      return id ? (
        <DecisionCard
          memoryId={id}
          text={text}
          removal={body.action === "removal_waiting"}
          was={str(body.was) || null}
          fromDecline={body.from === "decline"}
        />
      ) : null;
    default:
      return null;
  }
}
