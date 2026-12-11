"use client";

import { useRef, useState, type KeyboardEvent, type ReactNode } from "react";

export type CallWay = "api" | "mcp" | "a2a";
const TABS: { id: CallWay; label: string }[] = [
  { id: "api", label: "API" },
  { id: "mcp", label: "MCP" },
  { id: "a2a", label: "A2A" },
];

/** Ways to call a built agent, as tabs (arrow keys move between them). */
export function CodeTabs({ panels }: { panels: Record<CallWay, ReactNode> }) {
  const [selected, setSelected] = useState(0);
  const tabs = useRef<(HTMLButtonElement | null)[]>([]);

  const onKeyDown = (e: KeyboardEvent, j: number) => {
    if (e.key !== "ArrowRight" && e.key !== "ArrowLeft") return;
    e.preventDefault();
    const next = (j + (e.key === "ArrowRight" ? 1 : TABS.length - 1)) % TABS.length;
    setSelected(next);
    tabs.current[next]?.focus();
  };

  return (
    <div className="code">
      <div className="tabs" role="tablist" aria-label="Ways to call an agent">
        {TABS.map((t, j) => (
          <button
            key={t.id}
            ref={(el) => {
              tabs.current[j] = el;
            }}
            type="button"
            role="tab"
            id={`tab-${t.id}`}
            aria-selected={j === selected}
            aria-controls={`code-${t.id}`}
            tabIndex={j === selected ? 0 : -1}
            onClick={() => setSelected(j)}
            onKeyDown={(e) => onKeyDown(e, j)}
          >
            {t.label}
          </button>
        ))}
      </div>
      {TABS.map((t, j) => (
        // Focusable panels, so a long line can be scrolled with the keyboard.
        <pre key={t.id} id={`code-${t.id}`} role="tabpanel" aria-labelledby={`tab-${t.id}`} hidden={j !== selected} tabIndex={0}>
          {panels[t.id]}
        </pre>
      ))}
    </div>
  );
}
