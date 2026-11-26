import { describe, expect, it } from "vitest";
import { canCancelRuns, canUnpublish, unpublishedText } from "../lib/unpublish";

describe("unpublishing (#276)", () => {
  it("is for owners, admins and publishers", () => {
    expect(canUnpublish(["owner"])).toBe(true);
    expect(canUnpublish(["admin"])).toBe(true);
    expect(canUnpublish(["publisher"])).toBe(true);
    expect(canUnpublish(["member", "operator"])).toBe(false);
  });

  it("offers to cancel runs only to those who may", () => {
    expect(canCancelRuns(["owner"])).toBe(true);
    expect(canCancelRuns(["operator"])).toBe(true);
    expect(canCancelRuns(["admin", "publisher"])).toBe(false);
  });

  it("says what it did", () => {
    const base = { agent_id: "a", status: "unpublished" as const, versions: ["1.1.0", "1.0.0"] };
    expect(unpublishedText({ ...base, triggers_paused: 0, runs_in_flight: 0, runs_cancelled: 0 }))
      .toBe("a is unpublished (2 versions).");
    expect(
      unpublishedText({ ...base, versions: ["1.0.0"], triggers_paused: 1, runs_in_flight: 2,
                        runs_cancelled: 1 }),
    ).toBe("a is unpublished (1 version). 1 trigger paused. 1 run cancelled. 2 runs still going will finish.");
  });
});
