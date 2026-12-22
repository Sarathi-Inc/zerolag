import { SHARED_WITH_YOU, sharedConnectionLine, type SharedConnection } from "@/lib/connections";

/** Colleagues' connections shared with the person: the app, who shared it, at what level. Nothing to change. */
export function SharedConnections({ rows }: { rows: SharedConnection[] }) {
  if (rows.length === 0) return null;
  return (
    <section aria-labelledby="shared-h" className="mt-8">
      <h2 id="shared-h" className="mb-3.5 text-[17px] font-bold tracking-tight text-text">
        {SHARED_WITH_YOU}
      </h2>
      <div className="overflow-hidden rounded-card border border-border bg-surface">
        <ul aria-labelledby="shared-h" className="divide-y divide-border">
          {rows.map((r) => (
            <li key={r.id} className="px-4 py-3">
              <span className="block truncate text-[15px] font-medium text-text">{r.label || r.app}</span>
              <span className="block text-[13px] text-muted">{sharedConnectionLine(r)}</span>
            </li>
          ))}
        </ul>
      </div>
    </section>
  );
}
