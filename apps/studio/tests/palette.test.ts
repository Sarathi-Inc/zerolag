import { describe, expect, it } from "vitest";
import { PALETTE_PAGES, defaultIndex, paletteItems } from "@/lib/palette";

const agents = [
  { id: "prj_a", name: "Helper One", href: "/agents/prj_a" },
  { id: "prj_b", name: "Helper Two", href: "/agents/prj_b" },
];

describe("paletteItems", () => {
  it("lists every page, then every agent, when nothing is typed", () => {
    const items = paletteItems("", agents);
    expect(items.map((i) => i.label)).toEqual([
      "Home",
      "Delegate",
      "Delegate history",
      "Approvals",
      "AI employees",
      "Knowledge",
      "Skills",
      "Memory",
      "Connections",
      "Usage",
      "Settings",
      "Helper One",
      "Helper Two",
    ]);
    expect(items[0]).toEqual({ label: "Home", hint: "Page", href: "/home" });
    expect(items.find((i) => i.label === "Connections")?.href).toBe("/connections");
    // Browser runs live in the task or employee that ran them; its logins are in Connections.
    expect(items.find((i) => i.label === "Browser")).toBeUndefined();
    expect(items.at(-1)).toEqual({ label: "Helper Two", hint: "Agent", href: "/agents/prj_b" });
    expect(items.find((i) => i.label === "Delegate")?.href).toBe("/delegate");
    expect(items.some((i) => i.startAgent !== undefined || i.delegate !== undefined)).toBe(false);
  });

  it("puts Delegate first, then Make it a job, then only the labels that contain the query", () => {
    const items = paletteItems("app", agents);
    expect(items[0]).toEqual({ label: "Delegate: “app”", hint: "Do it now", delegate: "app" });
    expect(items[1]).toEqual({ label: "Make it a job: “app”", hint: "New agent", startAgent: "app" });
    expect(items.slice(2).map((i) => i.label)).toEqual(["Approvals"]);
  });

  it("hands the typed words to Delegate", () => {
    expect(paletteItems("brief me", agents)[0]).toEqual({
      label: "Delegate: “brief me”",
      hint: "Do it now",
      delegate: "brief me",
    });
  });

  it("matches without regard to case, agents included", () => {
    const items = paletteItems("ONE", agents);
    expect(items.slice(2).map((i) => i.label)).toEqual(["Helper One"]);
    expect(items[0].delegate).toBe("ONE");
    expect(items[1].startAgent).toBe("ONE");
  });

  it("trims the query", () => {
    expect(paletteItems("   ", agents)).toHaveLength(PALETTE_PAGES.length + agents.length);
    expect(paletteItems("  usage ", agents)[0].delegate).toBe("usage");
    expect(paletteItems("  usage ", agents)[1].startAgent).toBe("usage");
  });

  it("keeps Delegate and Make it a job alone when nothing matches", () => {
    expect(paletteItems("write my weekly report", agents).map((i) => i.hint)).toEqual(["Do it now", "New agent"]);
  });
});

describe("defaultIndex", () => {
  it("selects the first match, so a page name plus Enter opens that page", () => {
    expect(defaultIndex(paletteItems("usage", agents))).toBe(2);
    expect(defaultIndex(paletteItems("", agents))).toBe(0);
  });

  it("selects Delegate when nothing else matches", () => {
    expect(defaultIndex(paletteItems("write my weekly report", agents))).toBe(0);
  });
});
