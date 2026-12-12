import { describe, expect, it } from "vitest";
import { PALETTE_PAGES, defaultIndex, paletteItems } from "@/lib/palette";

const agents = [
  { id: "prj_a", name: "Support replies", href: "/agents/prj_a" },
  { id: "prj_b", name: "Invoice chaser", href: "/agents/prj_b" },
];

describe("paletteItems", () => {
  it("lists every page, then every agent, when nothing is typed", () => {
    const items = paletteItems("", agents);
    expect(items.map((i) => i.label)).toEqual([
      "Home",
      "Assistant",
      "Approvals",
      "Agents",
      "Knowledge",
      "Memory",
      "Connections",
      "Usage",
      "Settings",
      "Support replies",
      "Invoice chaser",
    ]);
    expect(items[0]).toEqual({ label: "Home", hint: "Page", href: "/home" });
    expect(items.find((i) => i.label === "Connections")?.href).toBe("/connections");
    expect(items.at(-1)).toEqual({ label: "Invoice chaser", hint: "Agent", href: "/agents/prj_b" });
    expect(items.some((i) => i.startAgent !== undefined)).toBe(false);
  });

  it("puts Make it a job first, then only the labels that contain the query", () => {
    const items = paletteItems("app", agents);
    expect(items[0]).toEqual({ label: "Make it a job: “app”", hint: "New agent", startAgent: "app" });
    expect(items.slice(1).map((i) => i.label)).toEqual(["Approvals"]);
  });

  it("matches without regard to case, agents included", () => {
    const items = paletteItems("SUPPORT", agents);
    expect(items.slice(1).map((i) => i.label)).toEqual(["Support replies"]);
    expect(items[0].startAgent).toBe("SUPPORT");
  });

  it("trims the query", () => {
    expect(paletteItems("   ", agents)).toHaveLength(PALETTE_PAGES.length + agents.length);
    expect(paletteItems("  usage ", agents)[0].startAgent).toBe("usage");
  });

  it("keeps Make it a job alone when nothing matches", () => {
    expect(paletteItems("write my weekly report", agents).map((i) => i.hint)).toEqual(["New agent"]);
  });
});

describe("defaultIndex", () => {
  it("selects the first match, so a page name plus Enter opens that page", () => {
    expect(defaultIndex(paletteItems("usage", agents))).toBe(1);
    expect(defaultIndex(paletteItems("", agents))).toBe(0);
  });

  it("selects Make it a job when nothing else matches", () => {
    expect(defaultIndex(paletteItems("write my weekly report", agents))).toBe(0);
  });
});
