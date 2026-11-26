"use client";

// A run's status, with why it ended (#169): a word and an icon, never colour alone.

import { Status, type Tone } from "@/components/Status";

const WORDS: Record<string, string> = {
  running: "Running",
  waiting: "Waiting",
  succeeded: "Succeeded",
  failed: "Failed",
  cancelled: "Cancelled",
};

export function runTone(status: string): Tone {
  return status === "succeeded"
    ? "ok"
    : status === "failed" || status === "cancelled"
      ? "danger"
      : status === "running" || status === "waiting"
        ? "wait"
        : "neutral";
}

export function RunStatus({ status, reason }: { status: string; reason: string | null }) {
  const word = WORDS[status] ?? status;
  return (
    <Status tone={runTone(status)} title={reason ?? undefined}>
      {word}
      {reason && status !== "succeeded" && status !== "running" ? `: ${reason}` : ""}
    </Status>
  );
}
