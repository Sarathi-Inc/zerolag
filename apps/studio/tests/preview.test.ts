import { describe, expect, it } from "vitest";
import { ApiError } from "@/lib/api";
import { isSessionGone, jsonOutput, runTokens } from "@/lib/data/preview";

describe("jsonOutput", () => {
  it("parses a whole JSON object or array", () => {
    expect(jsonOutput('{"a": 1}')).toEqual({ a: 1 });
    expect(jsonOutput(" [1, 2] \n")).toEqual([1, 2]);
  });
  it("leaves text, scalars and broken JSON alone", () => {
    expect(jsonOutput("Shipping takes 3 days.")).toBeNull();
    expect(jsonOutput("42")).toBeNull();
    expect(jsonOutput('{"a": ')).toBeNull();
    expect(jsonOutput(null)).toBeNull();
    expect(jsonOutput("")).toBeNull();
  });
});

describe("runTokens", () => {
  it("adds what the agent reported", () => {
    expect(runTokens({ input_tokens: 10, output_tokens: 5 })).toBe(15);
    expect(runTokens({ input_tokens: 10, output_tokens: null })).toBe(10);
    expect(runTokens({ input_tokens: 0, output_tokens: 0 })).toBe(0);
  });
  it("is null when no count came back, so no 0 tokens is shown", () => {
    expect(runTokens({ input_tokens: null, output_tokens: null })).toBeNull();
  });
});

describe("isSessionGone", () => {
  it("is true for an ended or missing session", () => {
    expect(isSessionGone(new ApiError(409, "Your test session ended — start again."))).toBe(true);
    expect(isSessionGone(new ApiError(409, "Start a test session first."))).toBe(true);
  });
  it("is false for other failures", () => {
    expect(isSessionGone(new ApiError(409, "Build and test the agent before trying it."))).toBe(false);
    expect(isSessionGone(new ApiError(504, "Your agent took too long to answer."))).toBe(false);
    expect(isSessionGone(new Error("network"))).toBe(false);
  });
});
