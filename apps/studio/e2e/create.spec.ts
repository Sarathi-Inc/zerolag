// The creation conversation against the real Zerolag API, with the scripted
// Anthropic mock (e2e/mock-anthropic.mjs) standing in for the model.
import { test, expect, expectNoA11yViolations, formReady, uniqueEmail, PASSWORD } from "./fixtures";
import type { Page } from "@playwright/test";

const SUPPORT_PROMPT = "Build a customer support agent that answers questions about orders and returns.";
const PLAN_NAME = "Customer FAQ Assistant";
const APPROVED_TEXT = "Plan approved. Building and testing agents arrives in the next update of Zerolag.";

const conversation = (page: Page) => page.getByRole("log", { name: "Conversation" });
const panel = (page: Page) => page.getByTestId("prd-panel");
const chatBox = (page: Page) => page.getByRole("textbox", { name: /Message Zerolag Agent Studio|What should change/ });
const toneQuestion = (page: Page) => conversation(page).getByRole("radiogroup", { name: "How should the agent sound?" });

/** /agents/new → empty project → send the support prompt. */
async function startSupport(page: Page) {
  await page.goto("/agents/new");
  await page.waitForURL(/\/agents\/new\/[\w-]+$/);
  const box = page.getByPlaceholder("Message Zerolag Agent Studio…");
  await expect(box).toBeFocused();
  await box.fill(SUPPORT_PROMPT);
  await box.press("Enter");
  await expect(conversation(page).getByText(SUPPORT_PROMPT)).toBeVisible();
  await expect(toneQuestion(page)).toBeVisible();
}

/** Waits for entrance animations, so contrast is measured on final colours. */
async function settle(page: Page) {
  await page.waitForFunction(() => document.getAnimations().every((a) => a.playState !== "running"));
}

async function toPrd(page: Page) {
  await startSupport(page);
  await toneQuestion(page).getByRole("radio", { name: "Friendly" }).click();
  await expect(panel(page)).toBeVisible();
  await expect(panel(page).getByText("v1", { exact: true })).toBeVisible();
  await expect(page.getByPlaceholder("What should change?")).toBeVisible();
}

async function send(page: Page, text: string) {
  const box = chatBox(page);
  await box.fill(text);
  await box.press("Enter");
}

test.describe("signed out", () => {
  test.use({ signedIn: false });

  test("full flow: sign up, describe, answer, change, approve, listed as Approved", async ({ page, account }) => {
    await page.goto("/sign-up");
    await formReady(page);
    await page.getByLabel("Full name").fill("Test Person");
    await page.getByLabel("Work email").fill(account.email);
    await page.getByLabel("Password", { exact: true }).fill(account.password);
    await page.getByRole("button", { name: "Create account" }).click();
    await expect(page).toHaveURL(/\/onboarding$/);

    await page.goto("/home");
    const home = page.getByPlaceholder("What would you like to build?");
    await home.fill(SUPPORT_PROMPT);
    await home.press("Enter");
    await page.waitForURL(/\/agents\/new\/[\w-]+$/);

    const log = conversation(page);
    await expect(log.getByText(SUPPORT_PROMPT)).toBeVisible();
    await expect(log.getByText("I can build that for you. Here's what I'm thinking:")).toBeVisible();
    await expect(log.getByRole("list", { name: "Proposed plan" }).getByRole("listitem")).toHaveCount(3);
    const q = toneQuestion(page);
    await expect(q.getByRole("radio")).toHaveText(["Friendly", "Professional", "Concise"]);
    await q.getByRole("radio", { name: "Friendly" }).click();
    await expect(q.getByRole("radio", { name: "Friendly" })).toBeChecked();

    const prd = panel(page);
    await expect(prd).toBeVisible();
    await expect(log.getByText(/^Here's the plan/)).toBeVisible();
    await expect(prd.getByRole("heading", { name: PLAN_NAME })).toBeVisible();
    await expect(prd.getByText("v1", { exact: true })).toBeVisible();
    for (const field of ["Job", "Template", "Input", "Output", "Rules", "Not doing", "Tone", "Examples", "Model"]) {
      await expect(prd.getByRole("term").filter({ hasText: new RegExp(`^${field}$`) })).toBeVisible();
    }
    await expect(prd.getByText("Chat agent")).toBeVisible();
    await expect(prd.getByTestId("prd-field-tone")).toContainText("Friendly and warm");
    // the model line shows the server's reason
    await expect(prd.getByTestId("prd-field-modelTier")).toContainText("Fast and low-cost — a short, single-purpose job.");

    await prd.getByRole("button", { name: "Request changes" }).click();
    await send(page, "Make it more formal");
    await expect(log.getByText("Make it more formal")).toBeVisible();
    await expect(prd.getByText("v2", { exact: true })).toBeVisible();
    await expect(prd.getByTestId("prd-field-tone")).toHaveAttribute("data-changed", "true");
    await expect(prd.getByTestId("prd-field-tone")).toContainText("Formal and courteous");
    await expect(prd.getByTestId("prd-field-tone")).toContainText("Updated in v2");
    await expect(prd.getByTestId("prd-field-job")).toHaveAttribute("data-changed", "false");

    await prd.getByRole("button", { name: "Approve" }).click();
    await expect(prd).toBeHidden();
    await expect(log.getByText(APPROVED_TEXT)).toBeVisible();
    await expect(page.getByText(/\d+\s*%/)).toHaveCount(0);
    await expect(page.getByRole("list", { name: "Build stages" })).toHaveCount(0);
    await expect(page.getByRole("textbox", { name: "This plan is approved." })).toBeDisabled();

    await log.getByRole("link", { name: "Back to Agents" }).click();
    await expect(page).toHaveURL(/\/agents$/);
    const row = page.getByRole("list", { name: "Agents" }).getByRole("link", { name: new RegExp(PLAN_NAME) });
    await expect(row).toBeVisible();
    await expect(row).toContainText("Approved");
    await expect(page.getByRole("list", { name: "Agents" }).getByRole("link")).toHaveCount(1);
  });
});

test("a request beyond Level 1 gets the decline, and no plan", async ({ page }) => {
  await page.goto("/agents/new");
  await page.waitForURL(/\/agents\/new\/[\w-]+$/);
  await send(page, "Build an agent that reads my Gmail");
  const log = conversation(page);
  const caps: { can_build: string } = await (await page.request.get("/api/capabilities")).json();
  await expect(log.getByText(/^I can't build that yet\./)).toBeVisible();
  await expect(log.getByText("What I can build today:")).toBeVisible();
  await expect(log.locator("strong", { hasText: "What I can build today:" })).toBeVisible();
  await expect(log.getByRole("listitem").filter({ hasText: caps.can_build })).toBeVisible();
  await expect(log.getByRole("listitem").filter({ hasText: "(Level 5)" })).toBeVisible();
  await expect(log.getByText(/\*\*/)).toHaveCount(0);
  await expect(panel(page)).toHaveCount(0);
  await expect(log.getByRole("button", { name: "View plan" })).toHaveCount(0);
  await expect(chatBox(page)).toBeEnabled();
});

test("while a turn runs the composer is busy and Thinking… shows", async ({ page }) => {
  await page.goto("/agents/new");
  await page.waitForURL(/\/agents\/new\/[\w-]+$/);
  let release!: () => void;
  const held = new Promise<void>((r) => (release = r));
  await page.route("**/api/projects/*/messages", async (route) => {
    await held;
    await route.continue();
  });
  await send(page, SUPPORT_PROMPT);
  const log = conversation(page);
  await expect(log.getByText(SUPPORT_PROMPT)).toBeVisible();
  await expect(page.getByRole("status").filter({ hasText: "Thinking…" })).toBeVisible();
  await expect(chatBox(page)).toHaveValue("");
  await chatBox(page).fill("one more");
  await expect(page.getByRole("button", { name: "Send", exact: true })).toBeDisabled();
  release();
  await expect(toneQuestion(page)).toBeVisible();
  await expect(page.getByRole("status").filter({ hasText: "Thinking…" })).toHaveCount(0);
  await expect(page.getByRole("button", { name: "Send", exact: true })).toBeEnabled();
});

test("a model error keeps the message and leaves the composer usable", async ({ page }) => {
  await page.goto("/agents/new");
  await page.waitForURL(/\/agents\/new\/[\w-]+$/);
  await send(page, "MOCK_500");
  const log = conversation(page);
  await expect(log.getByText("Something went wrong on my side — try again.")).toBeVisible();
  await expect(log.locator('[data-testid="message"][data-role="user"]')).toHaveText([/^MOCK_500/]);
  await expect(chatBox(page)).toBeEnabled();
  await send(page, SUPPORT_PROMPT.replace("Build", "Please build"));
  await expect(log.getByText("Mock reply.").or(toneQuestion(page))).toBeVisible();
  await page.reload();
  await expect(conversation(page).getByText("MOCK_500")).toBeVisible();
});

test("an API error shows its detail as a toast; the text comes back and the composer re-enables", async ({ page }) => {
  await page.goto("/agents/new");
  await page.waitForURL(/\/agents\/new\/[\w-]+$/);
  for (const [status, detail] of [
    [500, "Zerolag hit a problem. Try again."],
    [409, "The builder is still working on your last message."],
  ] as const) {
    await page.route("**/api/projects/*/messages", (route) =>
      route.fulfill({ status, contentType: "application/json", body: JSON.stringify({ detail }) }),
    );
    await send(page, "Build a support agent");
    await expect(page.getByText(detail)).toBeVisible();
    await expect(chatBox(page)).toHaveValue("Build a support agent");
    await expect(chatBox(page)).toBeEnabled();
    await expect(page.getByRole("button", { name: "Send", exact: true })).toBeEnabled();
    await expect(page.getByTestId("message")).toHaveCount(0);
    await page.unroute("**/api/projects/*/messages");
  }
  await page.getByRole("button", { name: "Send", exact: true }).click();
  await expect(toneQuestion(page)).toBeVisible();
});

test("the daily cap during a turn is a plain message", async ({ page }) => {
  await page.goto("/agents/new");
  await page.waitForURL(/\/agents\/new\/[\w-]+$/);
  await send(page, "MOCK_CAP");
  // under the cap, a provider 429 reads as the generic error; either way, no crash
  await expect(conversation(page).getByText(/spend limit|Something went wrong on my side/)).toBeVisible();
  await expect(chatBox(page)).toBeEnabled();
});

test("double approve approves once", async ({ page }) => {
  await toPrd(page);
  const approvals: string[] = [];
  page.on("request", (r) => {
    if (r.method() === "POST" && /\/api\/projects\/[^/]+\/approve$/.test(r.url())) approvals.push(r.url());
  });
  await panel(page).getByRole("button", { name: "Approve" }).dblclick();
  await expect(conversation(page).getByText(APPROVED_TEXT)).toBeVisible();
  await expect(conversation(page).getByText(APPROVED_TEXT)).toHaveCount(1);
  expect(approvals).toHaveLength(1);
  await expect(page.getByText("This plan is already approved.")).toHaveCount(0);
  const listed = await (await page.request.get("/api/projects")).json();
  expect(listed.map((p: { status: string }) => p.status)).toEqual(["approved"]);
});

test("the model size can be switched before approving", async ({ page }) => {
  await toPrd(page);
  const model = panel(page).getByTestId("prd-field-modelTier");
  const sizes = model.getByRole("radiogroup", { name: "Model size" });
  await expect(sizes.getByRole("radio", { name: "Small" })).toBeChecked();
  await sizes.getByRole("radio", { name: "Standard" }).click();
  await expect(sizes.getByRole("radio", { name: "Standard" })).toBeChecked();
  const approve = page.waitForRequest((r) => /\/approve$/.test(r.url()));
  await panel(page).getByRole("button", { name: "Approve" }).click();
  expect((await approve).postDataJSON()).toEqual({ modelTier: "standard" });
  await expect(conversation(page).getByText(APPROVED_TEXT)).toBeVisible();
  await conversation(page).getByRole("button", { name: "View plan" }).click();
  await expect(panel(page).getByText("v2", { exact: true })).toBeVisible();
  await expect(panel(page).getByTestId("prd-field-modelTier")).toContainText("Standard model");
  await expect(panel(page).getByRole("button", { name: "Approve" })).toHaveCount(0);
});

test("refresh keeps the conversation and the plan", async ({ page }) => {
  await startSupport(page);
  const url = page.url();
  await page.reload();
  expect(page.url()).toBe(url);
  const log = conversation(page);
  await expect(log.getByText(SUPPORT_PROMPT)).toBeVisible();
  await expect(log.getByRole("list", { name: "Proposed plan" }).getByRole("listitem")).toHaveCount(3);
  await expect(toneQuestion(page)).toBeVisible();

  await toneQuestion(page).getByRole("radio", { name: "Friendly" }).click();
  await expect(panel(page)).toBeVisible();
  await page.reload();
  await expect(panel(page)).toBeVisible();
  await expect(panel(page).getByText("v1", { exact: true })).toBeVisible();
  await expect(toneQuestion(page).getByRole("radio", { name: "Friendly" })).toBeChecked();
  await expect(conversation(page).locator('[data-testid="message"][data-role="user"]')).toHaveText([
    new RegExp(`^${SUPPORT_PROMPT}`),
    /^Friendly/,
  ]);
});

test("skipping the question sends Skip", async ({ page }) => {
  await startSupport(page);
  await conversation(page).getByRole("button", { name: "Skip" }).click();
  await expect(panel(page)).toBeVisible();
  await expect(conversation(page).getByText("Skipped")).toBeVisible();
});

test("another person's project is a 404", async ({ page, browser }) => {
  const other = await browser.newContext({ baseURL: "http://localhost:3100" });
  const signup = await other.request.post("/api/auth/signup", { data: { email: uniqueEmail("other"), password: PASSWORD } });
  expect(signup.status()).toBe(201);
  const created = await other.request.post("/api/projects", { data: {} });
  expect(created.status()).toBe(201);
  const { id } = await created.json();
  await other.close();

  await page.goto(`/agents/new/${id}`);
  await expect(page.getByRole("heading", { name: "We couldn't find that page" })).toBeVisible();
  await page.goto("/agents/new/prj_does_not_exist");
  await expect(page.getByRole("heading", { name: "We couldn't find that page" })).toBeVisible();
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

test(`a11y approved conversation`, async ({ page }) => {
  await toPrd(page);
  await panel(page).getByRole("button", { name: "Approve" }).click();
  await expect(conversation(page).getByText(APPROVED_TEXT)).toBeVisible();
  await settle(page);
  await expectNoA11yViolations(page);
});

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
  await expect(box).toBeFocused();
  await box.fill("Make it more formal");
  await box.press("Enter");
  await expect(conversation(page).getByText("Done — I've made the tone more formal.")).toBeVisible();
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
  const q = toneQuestion(page);
  await q.getByRole("radio", { name: "Friendly" }).focus();
  await page.keyboard.press("ArrowDown");
  await expect(q.getByRole("radio", { name: "Professional" })).toBeFocused();
  await expect(q.getByRole("radio", { name: "Professional" })).toBeChecked();
  await expect(log.getByText("Press Enter to choose")).toBeVisible();
  await page.waitForTimeout(300);
  await expect(userTurns).toHaveCount(1);
  await page.keyboard.press("Enter");
  await expect(userTurns).toHaveCount(2);
  await expect(userTurns.nth(1)).toContainText("Professional");
  await expect(panel(page).getByTestId("prd-field-tone")).toContainText("Professional");
});

test("a synthetic click on an option answers it", async ({ page }) => {
  await startSupport(page);
  const userTurns = conversation(page).locator('[data-testid="message"][data-role="user"]');
  await toneQuestion(page).getByRole("radio", { name: "Concise" }).dispatchEvent("click");
  await expect(userTurns).toHaveCount(2);
  await expect(userTurns.nth(1)).toContainText("Concise");
});

test("new question cards are announced once", async ({ page }) => {
  await startSupport(page);
  await expect(page.getByTestId("announcer")).toHaveText("How should the agent sound?");
  await page.reload();
  await expect(toneQuestion(page)).toBeVisible();
  await page.waitForTimeout(300);
  await expect(page.getByTestId("announcer")).toHaveText("");
});

test("the draft page fits the viewport", async ({ page }) => {
  await startSupport(page);
  const fits = await page.evaluate(() => document.scrollingElement!.scrollHeight <= window.innerHeight + 1);
  expect(fits, "no page-level scroll").toBe(true);
  await expect(chatBox(page)).toBeInViewport();
});

test("leaving /agents/new before the project exists stays put", async ({ page }, info) => {
  test.skip(info.project.name !== "desktop", "uses the sidebar link");
  await page.route("**/api/projects", async (route) => {
    if (route.request().method() !== "POST") return route.continue();
    await new Promise((r) => setTimeout(r, 1500));
    await route.continue();
  });
  await page.goto("/agents/new");
  await page.getByTestId("sidebar").getByRole("link", { name: "Agents", exact: true }).click();
  await expect(page).toHaveURL(/\/agents$/);
  await page.waitForTimeout(2000);
  await expect(page).toHaveURL(/\/agents$/);
});
