import { afterEach, beforeEach, describe, expect, it } from "vitest";
import {
  agentShareLine,
  createToken,
  getProjectRun,
  getUsageReport,
  listProjectRuns,
  listProjectVersions,
  listTokens,
  revokeToken,
} from "@/lib/data";
import { compactTokens, formatUsd } from "@/lib/money";
import { ApiError } from "@/lib/api";
import type { UsageReport } from "@/lib/data/types";

describe("formatUsd", () => {
  it("shows 2 decimals, and 4 under a cent", () => {
    expect(formatUsd(0)).toBe("$0.00");
    expect(formatUsd(5)).toBe("$5.00");
    expect(formatUsd(0.42)).toBe("$0.42");
    expect(formatUsd(12.345)).toBe("$12.35");
    expect(formatUsd(0.0001)).toBe("$0.0001");
    expect(formatUsd(0.00487)).toBe("$0.0049");
    expect(formatUsd(0.01)).toBe("$0.01");
    expect(formatUsd(0.00995)).toBe("$0.01");
    expect(formatUsd(0.00999)).toBe("$0.01");
    expect(formatUsd(0.00001)).toBe("<$0.0001");
  });
  it("never prints NaN", () => {
    expect(formatUsd(Number.NaN)).toBe("$0.00");
  });
  it("compacts token counts", () => {
    expect(compactTokens(950)).toBe("950");
    expect(compactTokens(12_400)).toBe("12.4k");
    expect(compactTokens(3_200_000)).toBe("3.2M");
  });
});

describe("agentShareLine", () => {
  it("says what deployed agents have used of their share", () => {
    const today: UsageReport["today"] = {
      spentUsd: 1.75,
      agentSpentUsd: 1.25,
      agentCapUsd: 3,
      capUsd: 5,
      resetsAt: "2026-11-30T00:00:00Z",
    };
    expect(agentShareLine(today)).toBe("Deployed agents: $1.25 of $3.00 today.");
  });
});

type Call = { url: string; method: string; body: unknown };

describe("usage, tokens, runs and versions call the API", () => {
  const calls: Call[] = [];
  const realFetch = globalThis.fetch;
  let reply: (url: string) => { status: number; json?: unknown } = () => ({ status: 200, json: {} });
  beforeEach(() => {
    calls.length = 0;
    globalThis.fetch = (async (url: string, init?: RequestInit) => {
      calls.push({ url, method: init?.method ?? "GET", body: init?.body ? JSON.parse(String(init.body)) : undefined });
      const r = reply(url);
      return r.status === 204
        ? new Response(null, { status: 204 })
        : new Response(JSON.stringify(r.json ?? {}), { status: r.status, headers: { "content-type": "application/json" } });
    }) as typeof fetch;
  });
  afterEach(() => {
    globalThis.fetch = realFetch;
  });

  it("usage for a window of days", async () => {
    await getUsageReport();
    await getUsageReport(7);
    expect(calls.map((c) => c.url)).toEqual(["/api/usage?days=30", "/api/usage?days=7"]);
  });

  it("lists only active dev tokens", async () => {
    reply = () => ({
      status: 200,
      json: [
        { id: "a", name: "Laptop", purpose: "dev", prefix: "zlm_abcdefgh", created_at: "2026-11-28T00:00:00Z", last_used_at: null, revoked_at: null },
        { id: "b", name: "Old", purpose: "dev", prefix: "zlm_zzzzzzzz", created_at: "2026-11-27T00:00:00Z", last_used_at: null, revoked_at: "2026-11-28T00:00:00Z" },
      ],
    });
    const list = await listTokens();
    expect(list.map((t) => t.id)).toEqual(["a"]);
    expect(calls[0]).toEqual({ url: "/api/model-tokens", method: "GET", body: undefined });
  });

  it("creates a token (plaintext once) and revokes one", async () => {
    reply = (url) =>
      url.endsWith("/x")
        ? { status: 204 }
        : { status: 201, json: { id: "x", name: "CI", prefix: "zlm_abcdefgh", token: "zlm_abcdefghSECRET" } };
    const { token, plaintext } = await createToken("  CI ");
    expect(plaintext).toBe("zlm_abcdefghSECRET");
    expect(token).toMatchObject({ id: "x", name: "CI", prefix: "zlm_abcdefgh" });
    expect(JSON.stringify(token)).not.toContain("SECRET");
    await revokeToken("x");
    expect(calls).toEqual([
      { url: "/api/model-tokens", method: "POST", body: { name: "CI" } },
      { url: "/api/model-tokens/x", method: "DELETE", body: {} },
    ]);
  });

  it("surfaces the token limit sentence", async () => {
    reply = () => ({ status: 409, json: { detail: "You have 10 tokens — revoke one first." } });
    await expect(createToken("eleventh")).rejects.toThrow(new ApiError(409, "You have 10 tokens — revoke one first."));
  });

  it("pages runs with the cursor and reads one run", async () => {
    reply = () => ({ status: 200, json: { source: "deployed", runs: [], nextCursor: null } });
    await listProjectRuns("prj_1");
    await listProjectRuns("prj_1", { limit: 5, cursor: "c 2" });
    await getProjectRun("prj_1", "run_9");
    expect(calls.map((c) => c.url)).toEqual([
      "/api/projects/prj_1/runs?limit=20",
      "/api/projects/prj_1/runs?limit=5&cursor=c%202",
      "/api/projects/prj_1/runs/run_9",
    ]);
  });

  it("an unreadable run answers with the API's own sentence", async () => {
    reply = () => ({ status: 502, json: { detail: "The agent's run history couldn't be read." } });
    await expect(getProjectRun("prj_1", "run_9")).rejects.toThrow(new ApiError(502, "The agent's run history couldn't be read."));
  });

  it("lists plan versions", async () => {
    reply = () => ({ status: 200, json: [] });
    await listProjectVersions("prj_1");
    expect(calls[0].url).toBe("/api/projects/prj_1/versions");
  });
});
