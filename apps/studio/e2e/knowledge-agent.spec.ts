// A knowledge agent end to end: a company knowledge base, a builder plan that connects it, the build
// (its citation cases run once the documents are ready), then a cited answer in the Test tab and a
// "doesn't know" answer once the document is switched off. The model is the scripted mock
// (e2e/mock-anthropic.mjs); the deploy and download parts are covered by the live smoke instead.
import { test, expect } from "./fixtures";

const PROMPT = "Build an assistant that answers questions about our policies from our documents.";
const NAME = "Policy Answers Assistant";
const KB = "Policy documents";
const REFUNDS = "# Refunds\n\nCustomers may return a Zephyrium blender within 45 days for a full refund. Refunds go back to the original card.\n";

test.describe("a knowledge agent", () => {
  test.setTimeout(240_000);

  test("build, cited answer in the Test tab, then the document is switched off", async ({ page }) => {
    // the company knowledge base, with one ready document
    const base = await page.request.post("/api/knowledge/bases", { data: { name: KB } });
    expect(base.status()).toBe(201);
    const kbId = (await base.json()).id as string;
    const up = await page.request.post(`/api/knowledge/bases/${kbId}/documents`, {
      multipart: { files: { name: "refunds.md", mimeType: "text/markdown", buffer: Buffer.from(REFUNDS) } },
    });
    expect(up.status()).toBe(202);
    await expect
      .poll(async () => (await (await page.request.get(`/api/knowledge/bases/${kbId}/documents`)).json())[0]?.status, {
        timeout: 180_000,
      })
      .toBe("ready");

    // the plan names the base; approve and build
    const mark = `[zl:${Date.now().toString(36)}${Math.random().toString(36).slice(2, 8)}:]`;
    const created = await page.request.post("/api/projects", { data: { prompt: `${PROMPT} ${mark}` } });
    expect(created.status()).toBe(201);
    const draft = await created.json();
    expect(draft.status).toBe("prd");
    const id = draft.id as string;
    expect(JSON.stringify(draft)).toContain(KB);
    expect((await page.request.post(`/api/projects/${id}/approve`, { data: {} })).status()).toBe(200);
    await expect
      .poll(async () => (await (await page.request.get(`/api/projects/${id}`)).json()).status, { timeout: 120_000 })
      .toBe("ready");

    // the build connected the base, and its citation cases ran (not "needs documents")
    const checklist = await (await page.request.get(`/api/knowledge/agents/${id}`)).json();
    expect(checklist.connected.map((c: { name: string }) => c.name)).toContain(KB);
    const build = await (await page.request.get(`/api/projects/${id}/build`)).json();
    expect(build.cases).toHaveLength(3);
    for (const c of build.cases as { passed: boolean; needs_documents: boolean }[]) {
      expect(c.needs_documents).toBe(false);
      expect(c.passed).toBe(true);
    }

    // the Test tab: a cited answer
    await page.goto(`/agents/${id}/test`);
    await page.getByRole("button", { name: /^(Start a test session|Start again)$/ }).click();
    const box = page.getByRole("textbox", { name: `Message ${NAME}…` });
    await expect(box).toBeVisible({ timeout: 60_000 });
    const log = page.getByRole("log", { name: "Test conversation" });
    await box.fill("How long do I have to return a Zephyrium blender?");
    await box.press("Enter");
    await expect(log.getByText(/45 days/)).toBeVisible({ timeout: 60_000 });
    await expect(log.getByText(/Refunds/).last()).toBeVisible();

    // switch the document off: the agent no longer cites it
    const docs = (await (await page.request.get(`/api/knowledge/bases/${kbId}/documents`)).json()) as { id: string }[];
    const off = await page.request.put(`/api/knowledge/agents/${id}/documents/${docs[0].id}`, { data: { enabled: false } });
    expect(off.status()).toBe(200);
    await box.fill("How many days do I have to return a Zephyrium blender?");
    await box.press("Enter");
    await expect(log.getByText("That isn't in the documents I have, so I can't say.")).toBeVisible({ timeout: 60_000 });
  });
});
