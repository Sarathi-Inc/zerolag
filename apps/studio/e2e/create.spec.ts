import { test, expect, expectNoA11yViolations } from "./fixtures";
import type { Page } from "@playwright/test";

const SUPPORT_PROMPT =
  "Build a customer support agent that can answer questions using our documentation, check order status and escalate complex issues to our support team.";

const conversation = (page: Page) => page.getByRole("log", { name: "Conversation" });
const panel = (page: Page) => page.getByTestId("prd-panel");
const chatBox = (page: Page) => page.getByRole("textbox", { name: /Message zerolag Agent Studio|What should change/ });

/** /agents/new → empty draft → send the support prompt. */
async function startSupport(page: Page) {
  await page.goto("/agents/new");
  await page.waitForURL(/\/agents\/new\/[\w-]+$/);
  const box = page.getByPlaceholder("Message zerolag Agent Studio…");
  await expect(box).toBeFocused();
  await box.fill(SUPPORT_PROMPT);
  await box.press("Enter");
  await expect(conversation(page).getByText(SUPPORT_PROMPT)).toBeVisible();
}

/** Waits for entrance animations, so contrast is measured on final colours. */
async function settle(page: Page) {
  await page.waitForFunction(() => document.getAnimations().every((a) => a.playState !== "running"));
}

async function toPrd(page: Page) {
  await startSupport(page);
  await page.getByRole("radio", { name: "Shopify" }).click();
  await page.getByRole("radio", { name: "Friendly" }).click();
  await expect(panel(page)).toBeVisible();
  await expect(panel(page).getByText("v1", { exact: true })).toBeVisible();
  await expect(page.getByPlaceholder("What should change?")).toBeVisible();
}

test("support flow end to end", async ({ page }) => {
  await page.goto("/home");
  const home = page.getByPlaceholder("What would you like to build?");
  await home.fill(SUPPORT_PROMPT);
  await home.press("Enter");
  await page.waitForURL(/\/agents\/new\/[\w-]+$/);

  const log = conversation(page);
  await expect(log.getByText(SUPPORT_PROMPT)).toBeVisible();
  await expect(log.getByText("I can build that for you. Here's what I'm thinking:")).toBeVisible();
  await expect(log.getByRole("list", { name: "Proposed plan" }).getByRole("listitem")).toHaveCount(3);
  await expect(log.getByText("A few quick questions to get started.")).toBeVisible();

  const q1 = log.getByRole("radiogroup", { name: "Where should I retrieve order information from?" });
  await expect(q1.getByRole("radio")).toHaveText(["Shopify", "Custom API", "I'll explain later"]);
  await expect(log.getByRole("button", { name: "Skip" })).toBeVisible();
  await q1.getByRole("radio", { name: "Shopify" }).click();
  await expect(q1.getByRole("radio", { name: "Shopify" })).toBeChecked();

  const q2 = log.getByRole("radiogroup", { name: "How should the agent sound?" });
  await expect(q2.getByRole("radio")).toHaveText(["Friendly", "Professional", "Concise"]);
  await q2.getByRole("radio", { name: "Friendly" }).click();

  await expect(log.getByText(/^Here's the plan/)).toBeVisible();
  const prd = panel(page);
  await expect(prd).toBeVisible();
  await expect(prd.getByRole("heading", { name: "Customer Support Agent" })).toBeVisible();
  await expect(prd.getByText("v1", { exact: true })).toBeVisible();
  for (const field of ["Job", "Template", "Input", "Output", "Rules", "Not doing", "Tone", "Examples", "Model"]) {
    await expect(prd.getByRole("term").filter({ hasText: new RegExp(`^${field}$`) })).toBeVisible();
  }
  await expect(prd.getByText("Chat agent")).toBeVisible();

  await prd.getByRole("button", { name: "Approve" }).click();
  await expect(prd).toBeHidden();

  const stages = page.getByRole("list", { name: "Build stages" }).getByRole("listitem");
  await expect(stages).toHaveCount(5);
  await expect(stages).toHaveText([
    /Understanding requirements/,
    /Writing the agent's instructions/,
    /Creating test cases/,
    /Running checks/,
    /Packaging the agent/,
  ]);
  for (let i = 0; i < 5; i++) await expect(stages.nth(i)).toContainText("Completed");
  await expect(page.getByText("Your agent is ready to test")).toBeVisible();
  await expect(page.getByText(/\d+\s*%/)).toHaveCount(0);

  const open = page.getByRole("link", { name: "Open agent" });
  const href = await open.getAttribute("href");
  expect(href).toMatch(/^\/agents\/customer-support-agent-[\w-]+$/);
  await expect(page.getByRole("link", { name: "Test it" })).toHaveAttribute("href", `${href}/test`);
  await open.click();
  await page.waitForURL(new RegExp(`${href}$`));
  await expect(page.getByRole("heading", { level: 2, name: "Agent capabilities" })).toBeVisible();

  await page.goto("/agents");
  const first = page.getByRole("list", { name: "Agents" }).getByRole("link").first();
  await expect(first).toHaveAttribute("href", href!);
  await expect(first).toContainText("Customer Support Agent");
});

test("request changes makes v2", async ({ page }) => {
  await toPrd(page);
  await panel(page).getByRole("button", { name: "Request changes" }).click();
  const box = page.getByPlaceholder("What should change?");
  await expect(box).toBeFocused();
  await box.fill("Make it more formal");
  await box.press("Enter");
  await expect(conversation(page).getByText("Make it more formal")).toBeVisible();
  const prd = panel(page);
  await expect(prd).toBeVisible();
  await expect(prd.getByText("v2", { exact: true })).toBeVisible();
  await expect(prd.getByText("v1", { exact: true })).toHaveCount(0);
  await expect(prd.getByTestId("prd-field-rules")).toHaveAttribute("data-changed", "true");
  await expect(prd.getByTestId("prd-field-rules")).toContainText("Updated");
  await expect(prd.getByTestId("prd-field-job")).toHaveAttribute("data-changed", "false");
});

test("refresh keeps the draft", async ({ page }) => {
  await startSupport(page);
  await page.getByRole("radio", { name: "Shopify" }).click();
  await expect(page.getByRole("radiogroup", { name: "How should the agent sound?" })).toBeVisible();
  const url = page.url();

  await page.reload();
  expect(page.url()).toBe(url);
  const log = conversation(page);
  await expect(log.getByText(SUPPORT_PROMPT)).toBeVisible();
  await expect(log.getByRole("list", { name: "Proposed plan" }).getByRole("listitem")).toHaveCount(3);
  await expect(log.getByRole("radio", { name: "Shopify" })).toBeChecked();
  await expect(log.getByRole("radiogroup", { name: "How should the agent sound?" })).toBeVisible();

  await log.getByRole("radio", { name: "Friendly" }).click();
  await expect(panel(page)).toBeVisible();
  await page.reload();
  await expect(panel(page)).toBeVisible();
  await expect(panel(page).getByText("v1", { exact: true })).toBeVisible();
});

test("double approve creates one agent", async ({ page }) => {
  await toPrd(page);
  const approve = panel(page).getByRole("button", { name: "Approve" });
  await approve.dblclick();
  await expect(page.getByText("Your agent is ready to test")).toBeVisible();
  await page.goto("/agents");
  const links = page.getByRole("list", { name: "Agents" }).getByRole("link");
  await expect(links).toHaveCount(6);
  await expect(links.filter({ hasText: "Customer Support Agent" })).toHaveCount(2);
});

test("composer keys", async ({ page }) => {
  await page.goto("/agents/new");
  await page.waitForURL(/\/agents\/new\/[\w-]+$/);
  await expect(page.getByRole("heading", { level: 1, name: "New agent" })).toBeVisible();
  await expect(page.getByRole("link", { name: "Back to agents" })).toHaveAttribute("href", "/agents");
  const box = chatBox(page);
  await expect(box).toBeFocused();
  const messages = page.getByTestId("message");
  await expect(messages).toHaveCount(0);

  await box.fill("line one");
  await box.press("Shift+Enter");
  await box.pressSequentially("line two");
  await expect(box).toHaveValue("line one\nline two");
  await expect(messages).toHaveCount(0);

  await box.fill("    ");
  await box.press("Enter");
  await page.waitForTimeout(300);
  await expect(messages).toHaveCount(0);
  await expect(box).toHaveValue("    ");

  await box.fill("Build a support agent");
  await box.evaluate((el) => {
    el.dispatchEvent(new KeyboardEvent("keydown", { key: "Enter", bubbles: true, cancelable: true, isComposing: true }));
  });
  await page.waitForTimeout(300);
  await expect(messages).toHaveCount(0);
  await expect(box).toHaveValue("Build a support agent");

  await box.press("Enter");
  await expect(messages.first()).toContainText("Build a support agent");
});

test("mobile PRD is full screen", async ({ page }, info) => {
  test.skip(info.project.name !== "mobile", "mobile layout only");
  await toPrd(page);
  await settle(page);
  const box = (await panel(page).boundingBox())!;
  const vp = page.viewportSize()!;
  expect(box.x).toBeLessThanOrEqual(0.5);
  expect(box.y).toBeLessThanOrEqual(0.5);
  expect(box.width).toBeGreaterThanOrEqual(vp.width - 1);
  expect(box.height).toBeGreaterThanOrEqual(vp.height - 1);
  await panel(page).getByRole("button", { name: "Close plan" }).click();
  await expect(panel(page)).toBeHidden();
  await page.getByRole("button", { name: "View plan" }).click();
  await expect(panel(page)).toBeVisible();
});

test("desktop PRD sits beside the chat", async ({ page }, info) => {
  test.skip(info.project.name !== "desktop", "desktop layout only");
  await toPrd(page);
  const p = (await panel(page).boundingBox())!;
  const log = (await conversation(page).boundingBox())!;
  const main = (await page.locator("main").boundingBox())!;
  expect(p.width / main.width).toBeGreaterThan(0.38);
  expect(p.width / main.width).toBeLessThan(0.5);
  expect(log.x + log.width).toBeLessThanOrEqual(p.x);
  expect(log.width).toBeGreaterThan(480);
  await expect(conversation(page)).toBeInViewport();
  await expect(conversation(page).getByRole("button", { name: "View plan" })).toBeInViewport();
});

for (const scheme of ["light", "dark"] as const) {
  test(`a11y draft with the PRD open (${scheme})`, async ({ page }) => {
    await page.emulateMedia({ colorScheme: scheme });
    await toPrd(page);
    await settle(page);
    await expectNoA11yViolations(page);
  });
}

test("the plan panel stays open through a change request at real speed", async ({ page }, info) => {
  test.skip(info.project.name !== "desktop", "the side panel is desktop only");
  test.setTimeout(60_000);
  await page.addInitScript(() => localStorage.setItem("zl-sample-delay", "40"));
  await toPrd(page);
  await page.evaluate(() => {
    const w = window as unknown as { __detached: boolean; __streamed: boolean };
    const el = document.querySelector('[data-testid="prd-panel"]')!;
    w.__detached = false;
    w.__streamed = false;
    new MutationObserver(() => {
      if (!el.isConnected) w.__detached = true;
      if (document.querySelector('[role="log"] [aria-busy="true"]')) w.__streamed = true;
    }).observe(document.body, { childList: true, subtree: true, attributes: true });
  });
  await panel(page).getByRole("button", { name: "Request changes" }).click();
  const box = page.getByPlaceholder("What should change?");
  await box.fill("Make it more formal");
  await box.press("Enter");
  await expect(conversation(page).getByText("Done. I've updated the plan.")).toBeVisible();
  await expect(panel(page).getByText("v2", { exact: true })).toBeVisible();
  const flags = await page.evaluate(() => {
    const w = window as unknown as { __detached: boolean; __streamed: boolean };
    return { __detached: w.__detached, __streamed: w.__streamed };
  });
  expect(flags.__streamed, "the reply streamed (real-delay path)").toBe(true);
  expect(flags.__detached, "the panel never left the page").toBe(false);
});

test("a synthetic click answers; arrow keys only select", async ({ page }) => {
  await startSupport(page);
  const log = conversation(page);
  const userTurns = log.locator('[data-testid="message"][data-role="user"]');
  await expect(userTurns).toHaveCount(1);
  const q1 = log.getByRole("radiogroup", { name: "Where should I retrieve order information from?" });
  await q1.getByRole("radio", { name: "Shopify" }).focus();
  await page.keyboard.press("ArrowDown");
  await expect(q1.getByRole("radio", { name: "Custom API" })).toBeFocused();
  await expect(q1.getByRole("radio", { name: "Custom API" })).toBeChecked();
  await expect(log.getByText("Press Enter to choose")).toBeVisible();
  await page.waitForTimeout(300);
  await expect(userTurns).toHaveCount(1);
  await page.keyboard.press("Enter");
  await expect(userTurns).toHaveCount(2);
  await expect(userTurns.nth(1)).toContainText("Custom API");

  const q2 = log.getByRole("radiogroup", { name: "How should the agent sound?" });
  await q2.getByRole("radio", { name: "Professional" }).dispatchEvent("click");
  await expect(userTurns).toHaveCount(3);
  await expect(userTurns.nth(2)).toContainText("Professional");
});

test("new question cards are announced once", async ({ page }) => {
  await startSupport(page);
  await expect(page.getByTestId("announcer")).toHaveText("Where should I retrieve order information from?");
  await page.getByRole("radio", { name: "Shopify" }).click();
  await expect(page.getByTestId("announcer")).toHaveText("How should the agent sound?");
  await page.reload();
  await expect(conversation(page).getByRole("radiogroup", { name: "How should the agent sound?" })).toBeVisible();
  await page.waitForTimeout(300);
  await expect(page.getByTestId("announcer")).toHaveText("");
});

test("the draft page fits the viewport", async ({ page }) => {
  await startSupport(page);
  await expect(page.getByRole("radiogroup", { name: "Where should I retrieve order information from?" })).toBeVisible();
  const fits = await page.evaluate(() => document.scrollingElement!.scrollHeight <= window.innerHeight + 1);
  expect(fits, "no page-level scroll").toBe(true);
  await expect(chatBox(page)).toBeInViewport();
});

test("leaving /agents/new before the draft exists stays put", async ({ page }, info) => {
  test.skip(info.project.name !== "desktop", "uses the sidebar link");
  await page.addInitScript(() => localStorage.setItem("zl-sample-delay", "2000"));
  await page.goto("/agents/new");
  await page.getByTestId("sidebar").getByRole("link", { name: "Agents", exact: true }).click();
  await expect(page).toHaveURL(/\/agents$/);
  await page.waitForTimeout(2600);
  await expect(page).toHaveURL(/\/agents$/);
});
