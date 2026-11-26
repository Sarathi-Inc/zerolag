import type { ReactNode } from "react";

/** An empty list says what to do next, with at most one action. */
export function EmptyState({ title, action }: { title: ReactNode; action?: ReactNode }) {
  return (
    <div className="empty">
      <p>{title}</p>
      {action}
    </div>
  );
}
