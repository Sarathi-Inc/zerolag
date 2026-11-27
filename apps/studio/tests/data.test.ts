import { afterEach, beforeEach, describe, expect, it, vi } from "vitest";
import {
  createDraft,
  createToken,
  getDeployment,
  getDraft,
  getUsage,
  listAgents,
  listTokens,
  listTemplates,
  advanceDraft,
  approvePrd,
  startDraft,
  takeQueuedMessage,
} from "@/lib/data";
import { initialStudioState, useStudio } from "@/lib/store";

const ORIGINAL_DELAY = process.env.NEXT_PUBLIC_SAMPLE_DELAY;
afterEach(() => {
  if (ORIGINAL_DELAY === undefined) delete process.env.NEXT_PUBLIC_SAMPLE_DELAY;
  else process.env.NEXT_PUBLIC_SAMPLE_DELAY = ORIGINAL_DELAY;
});

beforeEach(() => {
  process.env.NEXT_PUBLIC_SAMPLE_DELAY = "0";
  useStudio.setState(initialStudioState());
});

describe("sample data", () => {
  it("listAgents returns the sample agents in order", async () => {
    const agents = await listAgents();
    expect(agents.map((a) => [a.name, a.status])).toEqual([
      ["Customer Support Agent", "active"],
      ["Research Assistant", "draft"],
      ["Lead Qualifier", "needs_attention"],
      ["Daily Report Bot", "paused"],
      [expect.stringMatching(/^Long Name Fixture/), "draft"],
    ]);
  });

  it("getDeployment returns null for Research Assistant", async () => {
    const agents = await listAgents();
    const research = agents.find((a) => a.name === "Research Assistant")!;
    expect(await getDeployment(research.id)).toBeNull();
    const support = agents[0];
    const dep = await getDeployment(support.id);
    expect(dep?.endpoints.api).toBe(`http://localhost:8000/agents/${support.id}/v1/runs`);
    expect(dep?.endpoints.mcp).toBe(`http://localhost:8000/agents/${support.id}/mcp`);
    expect(dep?.endpoints.a2a).toBe(
      `http://localhost:8000/agents/${support.id}/.well-known/agent-card.json`,
    );
  });

  it("has the Level 1 templates", async () => {
    const templates = await listTemplates();
    expect(templates.map((t) => t.name)).toEqual([
      "Customer FAQ assistant",
      "Writing assistant",
      "Ticket classifier",
      "Meeting-notes summarizer",
    ]);
    expect(templates.every((t) => t.prompt.startsWith("Build a"))).toBe(true);
  });

  it("usage is $0.42 of $5.00 as the API returns it", async () => {
    const u = await getUsage();
    expect(u.spent_usd).toBe("0.420000");
    expect(u.cap_usd).toBe("5.00");
  });
});

describe("tokens", () => {
  it("createToken returns plaintext once; listTokens never has it", async () => {
    const { token, plaintext } = await createToken("CI");
    expect(plaintext.startsWith("zlm_")).toBe(true);
    expect(token.prefix).toBe(plaintext.slice(0, 12));
    const list = await listTokens();
    expect(list.some((t) => t.id === token.id)).toBe(true);
    expect(JSON.stringify(list)).not.toContain(plaintext);
    expect(list.every((t) => !("plaintext" in t) && !("token" in t))).toBe(true);
  });
});

describe("creation", () => {
  const calls: { url: string; method: string; body: unknown }[] = [];
  const realFetch = globalThis.fetch;
  beforeEach(() => {
    calls.length = 0;
    globalThis.fetch = (async (url: string, init?: RequestInit) => {
      calls.push({ url, method: init?.method ?? "GET", body: init?.body ? JSON.parse(String(init.body)) : undefined });
      return new Response(JSON.stringify({ id: "prj_1" }), { status: 201, headers: { "content-type": "application/json" } });
    }) as typeof fetch;
  });
  afterEach(() => {
    globalThis.fetch = realFetch;
  });

  it("maps each step to the projects API", async () => {
    await createDraft("  Build a FAQ bot ");
    await createDraft("");
    await getDraft("prj_1");
    await advanceDraft("prj_1", "Friendly");
    await approvePrd("prj_1");
    await approvePrd("prj_1", "standard");
    expect(calls).toEqual([
      { url: "/api/projects", method: "POST", body: { prompt: "Build a FAQ bot" } },
      { url: "/api/projects", method: "POST", body: {} },
      { url: "/api/projects/prj_1", method: "GET", body: undefined },
      { url: "/api/projects/prj_1/messages", method: "POST", body: { text: "Friendly" } },
      { url: "/api/projects/prj_1/approve", method: "POST", body: {} },
      { url: "/api/projects/prj_1/approve", method: "POST", body: { modelTier: "standard" } },
    ]);
  });

  it("every write is a JSON request with a JSON body (the API's CSRF guard)", async () => {
    const writes: { headers: HeadersInit | undefined; body: BodyInit | null | undefined }[] = [];
    globalThis.fetch = (async (_url: string, init?: RequestInit) => {
      writes.push({ headers: init?.headers, body: init?.body });
      return new Response(JSON.stringify({ id: "prj_1" }), { status: 200, headers: { "content-type": "application/json" } });
    }) as typeof fetch;
    await createDraft("");
    await advanceDraft("prj_1", "Friendly");
    await approvePrd("prj_1");
    expect(writes).toHaveLength(3);
    for (const w of writes) {
      expect(w.headers).toEqual({ "Content-Type": "application/json" });
      expect(() => JSON.parse(String(w.body))).not.toThrow();
    }
  });

  it("startDraft makes an empty project and queues the description once", async () => {
    const id = await startDraft("Build a FAQ bot");
    expect(calls).toEqual([{ url: "/api/projects", method: "POST", body: {} }]);
    expect(takeQueuedMessage(id)).toBe("Build a FAQ bot");
    expect(takeQueuedMessage(id)).toBeNull();
  });

  it("the queued description survives a reload in the same tab (sessionStorage)", async () => {
    const store = new Map<string, string>();
    vi.stubGlobal("window", {
      sessionStorage: {
        getItem: (k: string) => store.get(k) ?? null,
        setItem: (k: string, v: string) => void store.set(k, v),
        removeItem: (k: string) => void store.delete(k),
      },
    });
    try {
      const id = await startDraft("Build a FAQ bot");
      expect(store.get(`zl-queued:${id}`)).toBe("Build a FAQ bot");
      // a reload drops the in-memory queue; only sessionStorage is left
      store.set("zl-queued:prj_reloaded", "Answer refund questions");
      expect(takeQueuedMessage("prj_reloaded")).toBe("Answer refund questions");
      expect(store.has("zl-queued:prj_reloaded")).toBe(false);
      expect(takeQueuedMessage("prj_reloaded")).toBeNull();
      expect(takeQueuedMessage(id)).toBe("Build a FAQ bot");
      expect(store.has(`zl-queued:${id}`)).toBe(false);
    } finally {
      vi.unstubAllGlobals();
    }
  });

  it("an API error surfaces its detail", async () => {
    globalThis.fetch = (async () =>
      new Response(JSON.stringify({ detail: "This plan is already approved." }), { status: 409 })) as unknown as typeof fetch;
    await expect(approvePrd("prj_1")).rejects.toMatchObject({ status: 409, detail: "This plan is already approved." });
  });
});
