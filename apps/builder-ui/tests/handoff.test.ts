import { describe, expect, test } from "vitest";
import { describeBoxShown, stashMessage, takeMessage } from "@/lib/handoff";

function memory() {
  const data = new Map<string, string>();
  return {
    getItem: (k: string) => data.get(k) ?? null,
    setItem: (k: string, v: string) => void data.set(k, v),
    removeItem: (k: string) => void data.delete(k),
  };
}
const throwing = {
  getItem: () => {
    throw new Error("SecurityError");
  },
  setItem: () => {
    throw new Error("SecurityError");
  },
  removeItem: () => {
    throw new Error("SecurityError");
  },
};

describe("handing the first message to the builder", () => {
  test("what's stashed is taken once", () => {
    const store = memory();
    stashMessage(store, "  When an invoice arrives, check it  ");
    expect(takeMessage(store)).toBe("When an invoice arrives, check it");
    expect(takeMessage(store)).toBeNull();
  });

  test("whitespace only is nothing", () => {
    const store = memory();
    stashMessage(store, "   \n ");
    expect(takeMessage(store)).toBeNull();
  });

  test("storage that throws gives nothing and doesn't throw", () => {
    expect(() => stashMessage(throwing, "hi")).not.toThrow();
    expect(takeMessage(throwing)).toBeNull();
  });

  test("only people who can build see the describe box", () => {
    expect(describeBoxShown(["member"])).toBe(false);
    expect(describeBoxShown([])).toBe(false);
    expect(describeBoxShown(["publisher"])).toBe(true);
    expect(describeBoxShown(["owner", "member"])).toBe(true);
  });
});
