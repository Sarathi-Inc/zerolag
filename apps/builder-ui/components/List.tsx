import type { ReactNode } from "react";
import { cls } from "./cls";

export function List({ children, label, className }: { children: ReactNode; label?: string; className?: string }) {
  return (
    <ul className={cls("list", className)} aria-label={label}>
      {children}
    </ul>
  );
}

/** One thing in a list: its mark, its name, a line of detail, and a status or an action at the end.
 *  With `href`, the name and detail are the link; the trailing part stays outside it, so a button
 *  there is never inside a link. */
export function Row({
  mark,
  title,
  detail,
  trailing,
  href,
}: {
  mark?: ReactNode;
  title: ReactNode;
  detail?: ReactNode;
  trailing?: ReactNode;
  href?: string;
}) {
  const body = (
    <>
      {mark}
      <span className="item-text">
        <span className="item-title">{title}</span>
        {detail && <span className="item-detail">{detail}</span>}
      </span>
    </>
  );
  return (
    <li className={cls("item", href && "item-linked")}>
      {href ? (
        <a className="item-main" href={href}>
          {body}
        </a>
      ) : (
        <div className="item-main">{body}</div>
      )}
      {trailing && <div className="item-trailing">{trailing}</div>}
    </li>
  );
}
