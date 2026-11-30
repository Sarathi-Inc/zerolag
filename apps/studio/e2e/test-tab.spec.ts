// The Test tab against the real agent: the API runs it in-process (ZEROLAG_RUNTIME=inprocess,
// playwright.config.ts) and its model calls go through the gateway to the scripted mock
// (e2e/mock-anthropic.mjs), which answers as the built agent.
import { test, expect, expectNoA11yViolations } from "./fixtures";
import type { Page } from "@playwright/test";

const SUPPORT_PROMPT = "Build a customer support agent that answers questions about orders and returns.";
const NAME = "Customer FAQ Assistant";
const GOOD_ANSWER = "Shipping usually takes 3 to 5 days.";
const FOLLOW_UP_ANSWER = "Glad to help again. Most items can be returned within 30 days of delivery.";

const mark = (flags = "") => `[zl:${Date.now().toString(36)}${Math.random().toString(36).slice(2, 8)}:${flags}]`;

/** A project built through the API (support plan, the mock's flags), waited on until `status`. */
async function builtProject(page: Page, flags = "", status = "ready") {
  const created = await page.request.post("/api/projects", { data: { prompt: `${SUPPORT_PROMPT} ${mark(flags)}` } });
  expect(created.status()).toBe(201);
  const { id } = await created.json();
  expect((await (await page.request.post(`/api/projects/${id}/messages`, { data: { text: "Friendly" } })).json()).status).toBe(
    "prd",
  );
  expect((await page.request.post(`/api/projects/${id}/approve`, { data: {} })).status()).toBe(200);
  await expect
    .poll(async () => (await (await page.request.get(`/api/projects/${id}`)).json()).status, { timeout: 30_000 })
    .toBe(status);
  return id as string;
}

const playground = (page: Page) => page.getByRole("region", { name: "Try your agent" });
const chatLog = (page: Page) => page.getByRole("log", { name: "Test conversation" });
const chatBox = (page: Page) => page.getByRole("textbox", { name: `Message ${NAME}…` });
const startButton = (page: Page) => page.getByRole("button", { name: /^(Start a test session|Start again)$/ });

async function say(page: Page, text: string) {
  await chatBox(page).fill(text);
  await chatBox(page).press("Enter");
}

/** Nothing secret ever reaches the page: no key, no token, no container address. */
async function expectNoSecrets(page: Page) {
  const html = await page.content();
  for (const secret of ["zlm_", "Bearer", "zl-preview-", ":8000", "AGENT_API_KEY"]) {
    expect(html, `page shows ${secret}`).not.toContain(secret);
  }
}

test.describe("the Test tab", () => {
  test.setTimeout(90_000);

  test("a Ready chat agent: start, two turns, reload keeps the session, End session", async ({ page }) => {
    const id = await builtProject(page);
    // hold the start a moment so its state is visible
    await page.route("**/api/projects/*/preview", async (route) => {
      if (route.request().method() === "POST") await new Promise((r) => setTimeout(r, 800));
      await route.fallback();
    });
    await page.goto(`/agents/${id}/test`);

    const cases = page.getByRole("region", { name: "Test cases" });
    await expect(cases).toContainText("3 of 3 passed");
    await expect(cases.getByRole("listitem")).toHaveCount(3);
    await expect(cases.getByRole("listitem").first()).toContainText("How long does shipping take?");

    await expect(page.getByText("Arrives in the next update")).toHaveCount(0);
    // a chat agent shows none of a long-running agent's Test tab
    await expect(page.getByText("Test tasks stop after 15 minutes.")).toHaveCount(0);
    await expect(page.getByRole("button", { name: "Start task" })).toHaveCount(0);
    await startButton(page).click();
    await expect(page.getByRole("status").filter({ hasText: "Starting your agent…" })).toBeVisible();
    await expect(chatBox(page)).toBeVisible({ timeout: 30_000 });
    await expect(page.getByText(/Private test session · ends at/)).toBeVisible();

    await say(page, "How long does shipping take?");
    const log = chatLog(page);
    await expect(log.getByTestId("message").filter({ hasText: "How long does shipping take?" })).toHaveAttribute(
      "data-role",
      "user",
    );
    await expect(log.getByText(GOOD_ANSWER, { exact: false })).toBeVisible();
    await say(page, "Can I return a sale item?");
    // the second turn carried the first: the agent answers as a follow-up
    await expect(log.getByText(FOLLOW_UP_ANSWER)).toBeVisible();
    await expect(log.locator('[data-role="assistant"]')).toHaveCount(2);
    await expect(log.locator('[data-role="user"]')).toHaveCount(2);
    await expectNoSecrets(page);

    // a reload picks the running session back up
    await page.reload();
    await expect(chatBox(page)).toBeVisible();
    await expect(startButton(page)).toHaveCount(0);

    await page.getByRole("button", { name: "End session" }).click();
    await expect(startButton(page)).toHaveText("Start a test session");
    await expect(chatBox(page)).toHaveCount(0);
    expect((await (await page.request.get(`/api/projects/${id}/preview`)).json()).status).toBe("stopped");
  });

  test("a session that ends elsewhere says so, and starts again", async ({ page }) => {
    const id = await builtProject(page);
    await page.goto(`/agents/${id}/test`);
    await startButton(page).click();
    await expect(chatBox(page)).toBeVisible({ timeout: 30_000 });
    // ended from another tab (or by the 15-minute cap)
    expect((await page.request.delete(`/api/projects/${id}/preview`, { data: {} })).status()).toBe(200);
    await say(page, "How long does shipping take?");
    await expect(page.getByText("Your test session ended — start again.")).toBeVisible();
    await expect(chatBox(page)).toHaveCount(0);
    await startButton(page).click();
    await expect(chatBox(page)).toBeVisible({ timeout: 30_000 });
    await expect(page.getByText("Your test session ended — start again.")).toHaveCount(0);
    await say(page, "How long does shipping take?");
    await expect(chatLog(page).getByText(GOOD_ANSWER, { exact: false })).toBeVisible();
  });

  test("an io agent: input → JSON output with the run's details", async ({ page }) => {
    const id = await builtProject(page, "io");
    await page.goto(`/agents/${id}/test`);
    await startButton(page).click();
    const input = page.getByRole("textbox", { name: "Input" });
    await expect(input).toBeVisible({ timeout: 30_000 });
    await expect(page.getByRole("button", { name: "Run" })).toBeDisabled();
    await input.fill("How long does shipping take?");
    await page.getByRole("button", { name: "Run" }).click();

    const result = page.getByRole("region", { name: "Output" });
    await expect(result.getByRole("status")).toContainText("Succeeded");
    await expect(result.locator("pre")).toContainText('"topic": "shipping"');
    await expect(result.locator("pre")).toContainText('"answer": "Shipping usually takes 3 to 5 days.');
    const details = result.getByRole("list", { name: "Run details" });
    await expect(details).toContainText("15 tokens");
    await expect(details).toContainText(/\d+(\.\d+)?\s?m?s/);
    await expect(input).toHaveValue("How long does shipping take?"); // kept, to tweak and rerun
    await expectNoSecrets(page);
  });

  test("unknown token counts aren't shown as 0 tokens", async ({ page }) => {
    const id = await builtProject(page, "io");
    await page.route("**/api/projects/*/preview/runs/*", async (route) => {
      const r = await route.fetch();
      await route.fulfill({ response: r, json: { ...(await r.json()), input_tokens: null, output_tokens: null } });
    });
    await page.goto(`/agents/${id}/test`);
    await startButton(page).click();
    const input = page.getByRole("textbox", { name: "Input" });
    await expect(input).toBeVisible({ timeout: 30_000 });
    await input.fill("How long does shipping take?");
    await page.getByRole("button", { name: "Run" }).click();
    const details = page.getByRole("region", { name: "Output" }).getByRole("list", { name: "Run details" });
    await expect(details).toContainText(/\d+(\.\d+)?\s?m?s/);
    await expect(details).not.toContainText("tokens");
  });

  test("ending again clears the last end's error first", async ({ page }) => {
    const id = await builtProject(page);
    await page.goto(`/agents/${id}/test`);
    await startButton(page).click();
    await expect(chatBox(page)).toBeVisible({ timeout: 30_000 });
    let calls = 0;
    let release: () => void = () => {};
    const held = new Promise<void>((r) => (release = r));
    await page.route("**/api/projects/*/preview", async (route) => {
      if (route.request().method() !== "DELETE") return route.fallback();
      calls += 1;
      if (calls === 1) return route.fulfill({ status: 502, json: { detail: "Zerolag couldn't reach Docker." } });
      await held;
      await route.fallback();
    });
    await page.getByRole("button", { name: "End session" }).click();
    await expect(page.getByText("Zerolag couldn't reach Docker.")).toBeVisible();
    await page.getByRole("button", { name: "End session" }).click();
    await expect.poll(() => calls).toBe(2);
    await expect(page.getByText("Zerolag couldn't reach Docker.")).toHaveCount(0); // gone while it runs
    release();
    await expect(startButton(page)).toHaveText("Start a test session");
  });

  test("an agent that isn't ready keeps the placeholder", async ({ page }) => {
    const id = await builtProject(page, "fail-once", "build_failed");
    await page.goto(`/agents/${id}/test`);
    await expect(page.getByRole("heading", { name: "Your agent isn't ready to test yet" })).toBeVisible();
    await expect(startButton(page)).toHaveCount(0);
    await expect(page.getByRole("link", { name: "See the build" })).toHaveAttribute("href", `/agents/new/${id}`);
  });

  for (const theme of ["light", "dark"] as const) {
    test(`a running session passes axe (${theme})`, async ({ page }) => {
      await page.addInitScript((t) => localStorage.setItem("zl-theme", t), theme);
      const id = await builtProject(page);
      await page.goto(`/agents/${id}/test`);
      await expect(startButton(page)).toBeVisible();
      await expectNoA11yViolations(page);
      await startButton(page).click();
      await expect(chatBox(page)).toBeVisible({ timeout: 30_000 });
      await say(page, "How long does shipping take?");
      await expect(chatLog(page).getByText(GOOD_ANSWER, { exact: false })).toBeVisible();
      await expect(playground(page)).toBeVisible();
      const overflow = await page.evaluate(() => document.scrollingElement!.scrollWidth - document.scrollingElement!.clientWidth);
      expect(overflow, "no horizontal scroll").toBeLessThanOrEqual(0);
      await expectNoA11yViolations(page);
      await page.getByRole("button", { name: "End session" }).click();
      await expect(startButton(page)).toBeVisible();
    });
  }
});
