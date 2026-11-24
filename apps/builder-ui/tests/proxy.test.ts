import { describe, expect, it } from "vitest";
import { target } from "@/lib/proxy";

describe("target", () => {
  it("keeps the path and query on the gateway", () => {
    expect(target("http://gw:8480/", ["v1", "runs", "abc"], "?limit=5")).toBe(
      "http://gw:8480/v1/runs/abc?limit=5",
    );
  });
  it("never leaves the gateway's host", () => {
    for (const path of [["@evil.example", "x"], ["..", "..", "x"], ["//evil.example"], ["a?b#c"]]) {
      const url = new URL(target("http://gw:8480", path, ""));
      expect(url.host).toBe("gw:8480");
      expect(url.pathname.startsWith("/")).toBe(true);
    }
    // ".." can't climb above the gateway's root.
    expect(new URL(target("http://gw:8480", ["..", "..", "x"], "")).pathname).toBe("/x");
  });
});
