"use client";

import { kindLabel, sourceLine, type MemoryRow } from "@/lib/memory";
import { DecisionCard } from "./memory-message";

/** Memories (and removals) that agents proposed and are waiting for the person's answer. */
export function MemoryWaiting({ rows, onChanged }: { rows: MemoryRow[]; onChanged: () => void }) {
  if (rows.length === 0) return null;
  return (
    <section aria-labelledby="mem-waiting" className="flex flex-col gap-3">
      <div className="flex flex-wrap items-baseline justify-between gap-x-4 gap-y-1">
        <h2 id="mem-waiting" className="text-xl font-semibold text-text">
          Waiting for you
        </h2>
        <span className="text-[13px] text-muted">Not used until you keep them</span>
      </div>
      <ul className="flex flex-col gap-2">
        {rows.map((r) => (
          <li key={r.id}>
            <DecisionCard
              memoryId={r.id}
              text={r.text}
              removal={!!r.removes_id}
              was={r.replaces_text}
              closes={r.closes}
              newer={r.conflicts_with}
              fromDecline={r.source_kind === "decline"}
              onDone={onChanged}
              // A removal or a close suggestion keeps Approve / Reject: "Keep" would read backwards.
              keep={!r.removes_id && !r.closes}
              meta={`${kindLabel(r.kind)} · ${sourceLine(r)}`}
            />
          </li>
        ))}
      </ul>
    </section>
  );
}
