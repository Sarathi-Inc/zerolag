"use client";

// A run's status, with why it ended (#169).

export function Status({ status, reason }: { status: string; reason: string | null }) {
  const tone =
    status === "succeeded" ? "ok" : status === "failed" || status === "cancelled" ? "bad" : "info";
  return (
    <span className={`badge ${tone}`} title={reason ?? undefined}>
      {status}
      {reason && status !== "succeeded" && status !== "running" ? `: ${reason}` : ""}
    </span>
  );
}
