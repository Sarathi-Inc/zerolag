/** The ⌘K palette's items: every page and agent, filtered by what's typed, and a way to hand
 *  the typed words over as a new agent. */

export interface PaletteItem {
  label: string;
  hint: string;
  href?: string;
  /** the words to start a new agent from */
  startAgent?: string;
}

export interface PaletteAgent {
  id: string;
  name: string;
  href: string;
}

export const PALETTE_PAGES: readonly { label: string; href: string }[] = [
  { label: "Home", href: "/home" },
  { label: "Assistant", href: "/assistant" },
  { label: "Approvals", href: "/approvals" },
  { label: "Agents", href: "/agents" },
  { label: "Knowledge", href: "/knowledge" },
  { label: "Memory", href: "/memory" },
  { label: "Connections", href: "/connections" },
  { label: "Browser", href: "/browser" },
  { label: "Usage", href: "/usage" },
  { label: "Settings", href: "/settings" },
];

export function paletteItems(query: string, agents: PaletteAgent[]): PaletteItem[] {
  const q = query.trim();
  const all: PaletteItem[] = [
    ...PALETTE_PAGES.map((p) => ({ label: p.label, hint: "Page", href: p.href })),
    ...agents.map((a) => ({ label: a.name, hint: "Agent", href: a.href })),
  ];
  if (!q) return all;
  const needle = q.toLowerCase();
  return [
    { label: `Make it a job: “${q}”`, hint: "New agent", startAgent: q },
    ...all.filter((i) => i.label.toLowerCase().includes(needle)),
  ];
}

/** Which item starts selected: the first page or agent that matches, so "usage" then Enter
 *  opens Usage; Make it a job when nothing else matches. */
export function defaultIndex(items: PaletteItem[]): number {
  const i = items.findIndex((x) => x.href !== undefined);
  return i === -1 ? 0 : i;
}
