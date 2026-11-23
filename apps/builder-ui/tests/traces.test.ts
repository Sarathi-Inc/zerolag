import { describe, expect, it } from "vitest";
import { traceUrl } from "../lib/traces";

describe("a run's trace", () => {
  it("searches Jaeger by the run's ID", () => {
    const url = new URL(traceUrl("exec_1", "http://127.0.0.1:16686/"));
    expect(url.pathname).toBe("/search");
    expect(JSON.parse(url.searchParams.get("tags") ?? "")).toEqual({ "execution.id": "exec_1" });
    expect([url.searchParams.get("lookback"), url.searchParams.get("limit")]).toEqual(["7d", "20"]);
  });
});
