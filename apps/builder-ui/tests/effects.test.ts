import { readdirSync, readFileSync, statSync } from "node:fs";
import { join, relative } from "node:path";
import { describe, expect, it } from "vitest";

// An effect returns nothing, or its cleanup. One written `useEffect(() => expr)` returns
// whatever `expr` does, and React calls that on the next change as if it were a cleanup.
// Chrome's scroll methods return a Promise (since about version 140), so
// `useEffect(() => el.scrollIntoView())` crashed the chat page with "is not a function"
// as soon as a message arrived (#252).

const ROOT = join(__dirname, "..");

function sources(dir: string): string[] {
  return readdirSync(dir).flatMap((name) => {
    const path = join(dir, name);
    if (statSync(path).isDirectory()) return name === "node_modules" ? [] : sources(path);
    return /\.(ts|tsx)$/.test(name) ? [path] : [];
  });
}

describe("effects", () => {
  it("never return the value of an expression", () => {
    const found = ["app", "lib"]
      .flatMap((dir) => sources(join(ROOT, dir)))
      .flatMap((path) =>
        readFileSync(path, "utf8")
          .split("\n")
          .map((line, i) => ({ line, at: `${relative(ROOT, path)}:${i + 1}` }))
          .filter(({ line }) => /use(Layout|Insertion)?Effect\(\s*(async\s*)?\(\)\s*=>\s*[^{\s]/.test(line))
          .map(({ at }) => at),
      );
    expect(found).toEqual([]);
  });
});
