import { describe, expect, it } from "vitest";
import { sampleInput } from "../lib/sample";

describe("a starting input", () => {
  it("has each property, with an empty value of its type", () => {
    expect(
      sampleInput({
        type: "object",
        properties: {
          message: { type: "string" },
          count: { type: "integer" },
          urgent: { type: "boolean" },
          tags: { type: "array" },
          priority: { type: "string", enum: ["high", "low"] },
          customer: { type: "object", properties: { id: { type: "string" } } },
        },
      }),
    ).toEqual({ message: "", count: 0, urgent: false, tags: [], priority: "high", customer: { id: "" } });
  });

  it("is empty for an agent that takes nothing", () => {
    expect(sampleInput(undefined)).toEqual({});
  });
});
