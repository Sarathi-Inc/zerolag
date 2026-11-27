import { describe, expect, it } from "vitest";
import { prdPanelOpen } from "@/components/studio/prd-open";

const base = { reviewing: true, streaming: false, version: 1, closedFor: null, viewing: false, shownVersion: null };

describe("prdPanelOpen", () => {
  it("waits for streaming to finish before the first automatic open", () => {
    expect(prdPanelOpen({ ...base, streaming: true })).toBe(false);
    expect(prdPanelOpen(base)).toBe(true);
  });
  it("stays open through streaming once a plan has been shown", () => {
    expect(prdPanelOpen({ ...base, version: 2, streaming: true, shownVersion: 1 })).toBe(true);
  });
  it("stays closed for the version the reader closed, and opens for a newer one", () => {
    expect(prdPanelOpen({ ...base, closedFor: 1, shownVersion: 1 })).toBe(false);
    expect(prdPanelOpen({ ...base, version: 2, closedFor: 1, shownVersion: 1, streaming: true })).toBe(true);
  });
  it("opens on request after approval and not otherwise", () => {
    expect(prdPanelOpen({ ...base, reviewing: false, shownVersion: 1 })).toBe(false);
    expect(prdPanelOpen({ ...base, reviewing: false, viewing: true, shownVersion: 1 })).toBe(true);
  });
});
