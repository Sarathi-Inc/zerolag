import { readFileSync } from "node:fs";
import { fileURLToPath } from "node:url";
import { describe, expect, test } from "vitest";
import { contrast, readTokens } from "@/lib/contrast";

const css = readFileSync(fileURLToPath(new URL("../styles/tokens.css", import.meta.url)), "utf8");
const tokens = readTokens(css);
const modes = [
  ["light", tokens.light],
  ["dark", tokens.dark],
] as const;

describe("Studio tokens", () => {
  test("every text pair reaches 4.5:1 in both modes", () => {
    const pairs: [string, string][] = [
      ["ink", "canvas"],
      ["ink", "surface"],
      ["ink", "sunken"],
      ["muted", "canvas"],
      ["muted", "surface"],
      ["muted", "sunken"],
      ["on-primary", "primary"],
      ["ok", "ok-bg"],
      ["wait", "wait-bg"],
      ["danger", "danger-bg"],
    ];
    for (const [mode, t] of modes) {
      for (const [fg, bg] of pairs) {
        const ratio = contrast(t[fg], t[bg]);
        expect(ratio, `${mode}: ${fg} on ${bg} = ${ratio.toFixed(2)}`).toBeGreaterThanOrEqual(4.5);
      }
    }
  });

  test("control edges and focus reach 3:1", () => {
    for (const [mode, t] of modes) {
      for (const fg of ["line-strong", "focus"]) {
        for (const bg of ["canvas", "surface"]) {
          const ratio = contrast(t[fg], t[bg]);
          expect(ratio, `${mode}: ${fg} on ${bg} = ${ratio.toFixed(2)}`).toBeGreaterThanOrEqual(3);
        }
      }
    }
  });

  test("the system-dark block matches the dark block", () => {
    const { system } = tokens;
    expect(Object.keys(tokens.dark).length).toBeGreaterThanOrEqual(16);
    expect(system).toEqual(tokens.dark);
  });

  test("the tokens are the spec's", () => {
    expect(tokens.light["line-strong"]).toBe("#7A8279");
    expect(tokens.dark["line-strong"]).toBe("#6B746C");
    expect(tokens.light.canvas).toBe("#F3F3EF");
    expect(tokens.dark.canvas).toBe("#141816");
  });

  test("contrast is WCAG's", () => {
    expect(contrast("#000000", "#FFFFFF")).toBeCloseTo(21, 2);
    expect(contrast("#777777", "#FFFFFF")).toBeCloseTo(4.48, 2);
  });
});
