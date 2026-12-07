"use client";

import type { MemoryRow } from "@/lib/memory";
import { DecisionCard } from "./memory-message";

/** Memories (and removals) that agents proposed and are waiting for the person's answer. */
export function MemoryWaiting({ rows, onChanged }: { rows: MemoryRow[]; onChanged: () => void }) {
  if (rows.length === 0) return null;
  return (
    <section aria-labelledby="mem-waiting" className="flex flex-col gap-3">
      <h2 id="mem-waiting" className="text-xl font-semibold text-text">
        Waiting for you
      </h2>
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
            />
          </li>
        ))}
      </ul>
    </section>
  );
}
