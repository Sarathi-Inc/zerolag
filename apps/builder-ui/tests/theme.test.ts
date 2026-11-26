import { describe, expect, test } from "vitest";
import { nextTheme, readTheme, writeTheme } from "@/lib/theme";

const store = (value: string | null) => ({ getItem: () => value });
const throwing = {
  getItem: () => {
    throw new Error("SecurityError");
  },
  setItem: () => {
    throw new Error("QuotaExceeded");
  },
};

describe("theme", () => {
  test("a stored choice is read back", () => {
    expect(readTheme(store("dark"))).toBe("dark");
    expect(readTheme(store("light"))).toBe("light");
  });

  test("anything else means the system decides", () => {
    expect(readTheme(store("purple"))).toBe("system");
    expect(readTheme(store(null))).toBe("system");
  });

  test("storage that throws means the system decides", () => {
    expect(readTheme(throwing)).toBe("system");
  });

  test("the toggle cycles system, light, dark", () => {
    expect(nextTheme("system")).toBe("light");
    expect(nextTheme("light")).toBe("dark");
    expect(nextTheme("dark")).toBe("system");
  });

  test("writing survives storage that throws, and system clears the choice", () => {
    expect(() => writeTheme(throwing as unknown as Storage, "dark")).not.toThrow();
    const saved: Record<string, string> = {};
    const mem = {
      setItem: (k: string, v: string) => (saved[k] = v),
      removeItem: (k: string) => delete saved[k],
    };
    writeTheme(mem, "dark");
    expect(saved["ab.theme"]).toBe("dark");
    writeTheme(mem, "system");
    expect(saved["ab.theme"]).toBeUndefined();
  });
});
