import { describe, expect, it } from "vitest";
import { safeNext } from "@/lib/api";

describe("safeNext", () => {
  const cases: [string, string][] = [
    ["//evil.com", "/home"],
    ["/\\evil.com", "/home"],
    ["/\t/evil.com", "/home"],
    ["/\n/evil.com", "/home"],
    ["/%09/evil.com", "/home"],
    ["https://x", "/home"],
    ["javascript:alert(1)", "/home"],
    ["", "/home"],
    ["/home?a=1", "/home?a=1"],
    ["/agents/x#y", "/agents/x#y"],
  ];
  it.each(cases)("%j -> %s", (input, out) => {
    expect(safeNext(input, "/home")).toBe(out);
  });
  it("null falls back", () => expect(safeNext(null, "/home")).toBe("/home"));
});
