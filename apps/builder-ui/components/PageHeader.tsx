import type { ReactNode } from "react";

/** A page's serif title, a line on what it's for, and its main actions. */
export function PageHeader({
  title,
  description,
  actions,
  mark,
}: {
  title: ReactNode;
  description?: ReactNode;
  actions?: ReactNode;
  mark?: ReactNode;
}) {
  return (
    <header className="page-head">
      {mark}
      <div className="page-titles">
        <h1>{title}</h1>
        {description && <p className="page-lede">{description}</p>}
      </div>
      {actions && <div className="actions">{actions}</div>}
    </header>
  );
}
