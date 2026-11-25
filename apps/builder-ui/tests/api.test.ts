import { describe, expect, it } from "vitest";
import { ApiError, client } from "../lib/api";

function fakeFetch(status: number, body: unknown) {
  const calls: { url: string; init: RequestInit }[] = [];
  const impl = (async (url: string, init: RequestInit) => {
    calls.push({ url, init });
    return new Response(body === undefined ? "" : JSON.stringify(body), { status });
  }) as unknown as typeof fetch;
  return { impl, calls };
}

function unexpected(): never {
  throw new Error("the call should have failed");
}

describe("the API client", () => {
  it("sends the access token as a bearer header, through /api", async () => {
    const { impl, calls } = fakeFetch(200, { agents: [] });
    const api = client(async () => "tok-123", "/api", impl);
    expect(await api.get("/v1/agents")).toEqual({ agents: [] });
    expect(calls[0].url).toBe("/api/v1/agents");
    expect((calls[0].init.headers as Record<string, string>).Authorization).toBe("Bearer tok-123");
  });

  it("sends no Authorization header without a token", async () => {
    const { impl, calls } = fakeFetch(200, {});
    await client(async () => null, "/api", impl).get("/v1/whoami");
    expect((calls[0].init.headers as Record<string, string>).Authorization).toBeUndefined();
  });

  it("says it's the UI, so a conversation started here is the UI's", async () => {
    const { impl, calls } = fakeFetch(201, { id: "cnv_1" });
    await client(async () => "t", "/api", impl).post("/v1/agents/a/conversations");
    expect((calls[0].init.headers as Record<string, string>)["X-Agent-Builder-Client"]).toBe("ui");
  });

  it("posts JSON", async () => {
    const { impl, calls } = fakeFetch(201, { id: "s1" });
    await client(async () => "t", "/api", impl).post("/v1/builder/sessions", { text: "hi" });
    expect(calls[0].init.method).toBe("POST");
    expect(calls[0].init.body).toBe('{"text":"hi"}');
  });

  it("turns the gateway's error into an ApiError with its code", async () => {
    const { impl } = fakeFetch(409, { error: { code: "invalid_input", message: "closed" } });
    const err = await client(async () => "t", "/api", impl).get("/x").then(unexpected, (e: unknown) => e as ApiError);
    expect(err).toBeInstanceOf(ApiError);
    expect([err.status, err.code, err.message, err.needsSignIn]).toEqual([409, "invalid_input", "closed", false]);
  });

  it("says a 401 needs sign-in", async () => {
    const { impl } = fakeFetch(401, { error: { code: "not_authenticated", message: "expired" } });
    const err = await client(async () => "t", "/api", impl).get("/x").then(unexpected, (e: unknown) => e as ApiError);
    expect(err.needsSignIn).toBe(true);
  });
});
