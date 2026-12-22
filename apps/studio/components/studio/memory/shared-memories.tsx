import { SHARED_MEMORIES_NOTE, SHARED_WITH_YOU, sharedMemoryLine, type SharedMemory } from "@/lib/memory";

/** Facts colleagues shared with the person: read only, nothing to change here. */
export function SharedMemories({ rows }: { rows: SharedMemory[] }) {
  if (rows.length === 0) return null;
  return (
    <section aria-labelledby="mem-shared" className="flex flex-col gap-3">
      <div className="flex flex-col gap-1">
        <h2 id="mem-shared" className="text-xl font-semibold text-text">
          {SHARED_WITH_YOU}
        </h2>
        <p className="text-[13px] text-muted">{SHARED_MEMORIES_NOTE}</p>
      </div>
      <ul aria-label={SHARED_WITH_YOU} className="overflow-hidden rounded-card border border-border bg-surface">
        {rows.map((r, i) => (
          <li key={i} className="border-b border-border px-4 py-3.5 last:border-b-0 sm:px-5">
            <p className="text-[15px] break-words whitespace-pre-wrap text-text">{r.text}</p>
            <p className="mt-1 text-xs text-muted">{sharedMemoryLine(r)}</p>
          </li>
        ))}
      </ul>
    </section>
  );
}
