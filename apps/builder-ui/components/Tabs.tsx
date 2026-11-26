"use client";

import { useRef, type KeyboardEvent, type ReactNode } from "react";

export type Tab = { id: string; label: ReactNode };

/** ARIA tabs: arrow keys, Home and End move between them. Pair each with a <TabPanel>. */
export function Tabs({
  tabs,
  selected,
  onSelect,
  prefix = "tabs",
  label,
}: {
  tabs: Tab[];
  selected: string;
  onSelect: (id: string) => void;
  prefix?: string;
  label?: string;
}) {
  const list = useRef<HTMLDivElement>(null);
  const move = (e: KeyboardEvent) => {
    const at = tabs.findIndex((t) => t.id === selected);
    const to =
      e.key === "ArrowRight" ? (at + 1) % tabs.length
      : e.key === "ArrowLeft" ? (at - 1 + tabs.length) % tabs.length
      : e.key === "Home" ? 0
      : e.key === "End" ? tabs.length - 1
      : -1;
    if (to < 0) return;
    e.preventDefault();
    onSelect(tabs[to].id);
    list.current?.querySelectorAll<HTMLButtonElement>('[role="tab"]')[to]?.focus();
  };
  return (
    <div className="seg" role="tablist" aria-label={label} ref={list} onKeyDown={move}>
      {tabs.map((t) => (
        <button
          key={t.id}
          type="button"
          role="tab"
          id={`${prefix}-tab-${t.id}`}
          aria-controls={`${prefix}-panel-${t.id}`}
          aria-selected={t.id === selected}
          tabIndex={t.id === selected ? 0 : -1}
          onClick={() => onSelect(t.id)}
        >
          {t.label}
        </button>
      ))}
    </div>
  );
}

export function TabPanel({
  id,
  selected,
  prefix = "tabs",
  children,
  className,
}: {
  id: string;
  selected: string;
  prefix?: string;
  children: ReactNode;
  className?: string;
}) {
  return (
    <div
      role="tabpanel"
      id={`${prefix}-panel-${id}`}
      aria-labelledby={`${prefix}-tab-${id}`}
      hidden={id !== selected}
      className={className}
    >
      {children}
    </div>
  );
}
