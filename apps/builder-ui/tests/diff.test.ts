import { describe, expect, it } from "vitest";
import { changed, diffLines } from "../lib/diff";

describe("the draft diff", () => {
  it("marks added and removed lines, keeping the rest", () => {
    const d = diffLines("a\nb\nc", "a\nB\nc\nd");
    expect(d).toEqual([
      { kind: "same", text: "a" },
      { kind: "removed", text: "b" },
      { kind: "added", text: "B" },
      { kind: "same", text: "c" },
      { kind: "added", text: "d" },
    ]);
    expect(changed(d)).toBe(3);
  });

  it("the first draft is all added; the same draft is unchanged", () => {
    expect(diffLines("", "x\ny").every((l) => l.kind === "added")).toBe(true);
    expect(changed(diffLines("x\ny", "x\ny"))).toBe(0);
  });
});
