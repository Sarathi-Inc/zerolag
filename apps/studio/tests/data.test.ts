import { afterEach, beforeEach, describe, expect, it } from "vitest";
import {
  addSource,
  createDraft,
  createToken,
  finishDraft,
  getDeployment,
  getDraft,
  getUsage,
  listAgents,
  listSources,
  listTokens,
  listTemplates,
  advanceDraft,
  approvePrd,
  getBuild,
  skipQuestion,
} from "@/lib/data";
import { initialStudioState, useStudio } from "@/lib/store";

const ORIGINAL_DELAY = process.env.NEXT_PUBLIC_SAMPLE_DELAY;
afterEach(() => {
  if (ORIGINAL_DELAY === undefined) delete process.env.NEXT_PUBLIC_SAMPLE_DELAY;
  else process.env.NEXT_PUBLIC_SAMPLE_DELAY = ORIGINAL_DELAY;
});

async function toBuilding(prompt: string): Promise<string> {
  const id = await createDraft(prompt);
  await advanceDraft(id, "Shopify");
  await advanceDraft(id, "later");
  await approvePrd(id);
  return id;
}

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

  it("has the board's knowledge sources and templates", async () => {
    const [support] = await listAgents();
    const sources = await listSources(support.id);
    expect(sources.map((s) => [s.name, s.detail, s.status])).toEqual([
      ["Product Documentation.pdf", "4.2 MB · 124 pages", "indexed"],
      ["help.acme.com", "323 pages · Auto-sync (daily)", "indexed"],
      ["Returns & Refund Policy.pdf", "1.1 MB · 16 pages", "indexed"],
    ]);
    expect((await listTemplates()).map((t) => t.name)).toEqual([
      "Customer support",
      "Research assistant",
      "Sales automation",
      "Report scheduler",
    ]);
  });

  it("addSource then listSources includes the new source as processing", async () => {
    const [support] = await listAgents();
    const added = await addSource(support.id, { kind: "website", name: "docs.acme.com" });
    expect(added.status).toBe("processing");
    const sources = await listSources(support.id);
    expect(sources).toHaveLength(4);
    expect(sources.find((s) => s.id === added.id)?.status).toBe("processing");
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
  it("picks the support script for a support prompt and generic otherwise", async () => {
    const a = await createDraft("Build a customer support agent");
    expect((await getDraft(a))?.scriptId).toBe("support");
    const b = await createDraft("something odd");
    expect((await getDraft(b))?.scriptId).toBe("generic");
  });

  it("template prompts map to their own scripts", async () => {
    const ids = [];
    for (const t of await listTemplates()) {
      const d = await createDraft(t.prompt);
      ids.push((await getDraft(d))?.scriptId);
    }
    expect(ids).toEqual(["support", "research", "sales", "reports"]);
  });

  it("runs the support script to a PRD, builds, and finishes once", async () => {
    const id = await createDraft("Build a customer support agent");
    let d = (await getDraft(id))!;
    expect(d.messages[0]).toMatchObject({ role: "user", text: "Build a customer support agent" });
    expect(d.status).toBe("conversing");
    d = await advanceDraft(id, "Shopify");
    d = await advanceDraft(id, "Please also handle Hindi");
    expect(d.status).toBe("prd");
    expect(d.prd?.version).toBe(1);
    d = await advanceDraft(id, "Make it shorter");
    expect(d.prd?.version).toBe(2);
    await approvePrd(id);
    const deadline = Date.now() + 5000;
    let build = await getBuild(id);
    while (!build.every((s) => s.status === "completed") && Date.now() < deadline) {
      await new Promise((r) => setTimeout(r, 20));
      build = await getBuild(id);
    }
    expect(build.every((s) => s.status === "completed")).toBe(true);
    const before = (await listAgents()).length;
    const a1 = await finishDraft(id);
    const a2 = await finishDraft(id);
    expect(a2).toBe(a1);
    expect((await listAgents()).length).toBe(before + 1);
    expect((await listAgents())[0].id).toBe(a1);
  });

  it("two same-named drafts finished back to back get distinct agents", async () => {
    const a = await toBuilding("Build a customer support agent");
    const b = await toBuilding("Build a customer support agent");
    const [x, y] = await Promise.all([finishDraft(a), finishDraft(b)]);
    expect(x).toBeTruthy();
    expect(y).toBeTruthy();
    expect(x).not.toBe(y);
    expect((await listAgents()).length).toBe(7);
  });

  it("an empty draft starts the script with the first message", async () => {
    const id = await createDraft("");
    let d = (await getDraft(id))!;
    expect(d.messages).toEqual([]);
    expect(d.status).toBe("conversing");
    d = await advanceDraft(id, "Build a customer support agent");
    expect(d.scriptId).toBe("support");
    expect(d.prompt).toBe("Build a customer support agent");
    expect(d.messages[0]).toMatchObject({ role: "user", text: "Build a customer support agent" });
    const texts = d.messages.map((m) => m.text);
    expect(texts).toContain("A few quick questions to get started.");
    expect(d.messages.at(-1)?.question?.text).toBe("Where should I retrieve order information from?");
    d = await advanceDraft(id, "Shopify");
    expect(d.messages.at(-1)?.question).toMatchObject({
      text: "How should the agent sound?",
      options: [{ label: "Friendly" }, { label: "Professional" }, { label: "Concise" }],
    });
  });

  it("skipping a question moves on without a user message", async () => {
    const id = await createDraft("Build a customer support agent");
    const before = (await getDraft(id))!.messages.length;
    const d = await skipQuestion(id);
    const q = d.messages.find((m) => m.question?.id === "orders")!.question!;
    expect(q.answer).toBe("");
    expect(d.messages.slice(before).some((m) => m.role === "user")).toBe(false);
    expect(d.messages.at(-1)?.question?.id).toBe("tone");
  });

  it("finishDraft returns null for a draft with no PRD or not building", async () => {
    const early = await createDraft("Build a customer support agent");
    expect(await finishDraft(early)).toBeNull();
    const planned = await createDraft("Build a customer support agent");
    await advanceDraft(planned, "Shopify");
    await advanceDraft(planned, "later");
    expect(await finishDraft(planned)).toBeNull();
    expect((await listAgents()).length).toBe(5);
  });
});
