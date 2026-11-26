import { describe, expect, test } from "vitest";
import type { ApprovalItem } from "@/lib/api";
import { summaryText, waitingByAgent } from "@/lib/waiting";

const item = (agent_id: string) => ({ agent_id }) as ApprovalItem;

describe("waiting for approval", () => {
  test("counts each agent's waiting steps", () => {
    const counts = waitingByAgent([item("a"), item("b"), item("a")]);
    expect(Object.fromEntries(counts)).toEqual({ a: 2, b: 1 });
  });

  test("no list (it failed to load) is no counts", () => {
    expect(waitingByAgent(null).size).toBe(0);
  });

  test("the summary line", () => {
    expect(summaryText(16, 3)).toBe("16 published, 3 waiting for approval");
    expect(summaryText(1, 1)).toBe("1 published, 1 waiting for approval");
    expect(summaryText(16, 0)).toBe("16 published");
    expect(summaryText(16, null)).toBe("16 published");
    expect(summaryText(0, null)).toBe("No agents yet");
  });
});
