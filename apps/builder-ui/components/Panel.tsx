import type { ReactNode } from "react";
import { cls } from "./cls";

/** A surface for one section of a page, with an optional heading and actions. */
export function Panel({
  title,
  description,
  actions,
  children,
  className,
  labelledBy,
}: {
  title?: ReactNode;
  description?: ReactNode;
  actions?: ReactNode;
  children?: ReactNode;
  className?: string;
  labelledBy?: string;
}) {
  return (
    <section className={cls("sheet", className)} aria-labelledby={labelledBy}>
      {(title || actions) && (
        <div className="sheet-head">
          <div className="sheet-titles">
            {title && <h2 id={labelledBy}>{title}</h2>}
            {description && <p className="muted small">{description}</p>}
          </div>
          {actions && <div className="actions">{actions}</div>}
        </div>
      )}
      {children}
    </section>
  );
}
