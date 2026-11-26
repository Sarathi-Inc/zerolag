/** Rows standing in for content that is loading. Still: no shimmer. */
export function Skeleton({ label, rows = 3 }: { label: string; rows?: number }) {
  return (
    <div className="skeleton" aria-busy="true" role="status">
      <span className="sr-only">{label}</span>
      {Array.from({ length: rows }, (_, i) => (
        <div key={i} className="skeleton-row" aria-hidden="true">
          <span className="skeleton-mark" />
          <span className="skeleton-lines">
            <span style={{ inlineSize: `${58 - i * 9}%` }} />
            <span style={{ inlineSize: `${34 + i * 7}%` }} />
          </span>
        </div>
      ))}
    </div>
  );
}
