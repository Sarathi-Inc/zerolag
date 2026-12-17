// The creation conversation against the real Zerolag API, with the scripted
// Anthropic mock (e2e/mock-anthropic.mjs) standing in for the model.
import {
  test,
  expect,
  describeNewAgent,
  emptyConversation,
  expectNoA11yViolations,
  formReady,
  uniqueEmail,
  PASSWORD,
} from "./fixtures";
import type { Page } from "@playwright/test";

const SUPPORT_PROMPT = "Build a customer support agent that answers questions about orders and returns.";
const PLAN_NAME = "Customer FAQ Assistant";
const READY_TEXT = "Your agent is ready — every test case passed.";
const STAGES = [
  "Writing the agent's instructions",
  "Writing test cases",
  "Checking the package",
  "Starting the agent",
  "Running test cases",
  "Ready",
];

const conversation = (page: Page) => page.getByRole("log", { name: "Conversation" });
const panel = (page: Page) => page.getByTestId("prd-panel");
const chatBox = (page: Page) => page.getByRole("textbox", { name: /Message Zerolag|What should change/ });
const toneQuestion = (page: Page) => conversation(page).getByRole("radiogroup", { name: "How should the agent sound?" });
const buildCard = (page: Page) => conversation(page).getByRole("region", { name: "Build" });
const stages = (page: Page) => page.getByRole("list", { name: "Build stages" });
const cases = (page: Page) => page.getByRole("list", { name: "Test cases" });

/** A unique build marker the mock reads (e2e/mock-anthropic.mjs): `[zl:<token>:<flags>]`. */
const mark = (flags = "") => `[zl:${Date.now().toString(36)}${Math.random().toString(36).slice(2, 8)}:${flags}]`;

/** A project with an approved support plan, made through the API: its build starts at once. */
async function approvedProject(page: Page, flags = "") {
  const created = await page.request.post("/api/projects", { data: { prompt: `${SUPPORT_PROMPT} ${mark(flags)}` } });
  expect(created.status()).toBe(201);
  const { id } = await created.json();
  const planned = await page.request.post(`/api/projects/${id}/messages`, { data: { text: "Friendly" } });
  expect((await planned.json()).status).toBe("prd");
  const approved = await page.request.post(`/api/projects/${id}/approve`, { data: {} });
  expect((await approved.json()).status).toBe("building");
  return id as string;
}

async function waitForStatus(page: Page, id: string, status: string) {
  await expect
    .poll(async () => (await (await page.request.get(`/api/projects/${id}`)).json()).status, { timeout: 30_000 })
    .toBe(status);
}

/** New agent → describe the support agent → its conversation sends it. */
async function startSupport(page: Page, prompt = SUPPORT_PROMPT) {
  await describeNewAgent(page, prompt);
  await expect(conversation(page).getByText(prompt)).toBeVisible();
  await expect(toneQuestion(page)).toBeVisible();
}

/** Waits for entrance animations, so contrast is measured on final colours. */
async function settle(page: Page) {
  await page.waitForFunction(() => document.getAnimations().every((a) => a.playState !== "running"));
}

async function toPrd(page: Page, prompt = SUPPORT_PROMPT) {
  await startSupport(page, prompt);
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

  test("full flow: sign up, describe, answer, change, approve, build, listed as Ready", async ({ page, account }) => {
    await page.goto("/sign-up");
    await formReady(page);
    await page.getByLabel("Full name").fill("Test Person");
    await page.getByLabel("Work email").fill(account.email);
    await page.getByLabel("Password", { exact: true }).fill(account.password);
    await page.getByRole("button", { name: "Create account" }).click();
    await expect(page).toHaveURL(/\/onboarding$/);

    await describeNewAgent(page, SUPPORT_PROMPT);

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
    await expect(buildCard(page)).toBeVisible();
    await expect(log.getByText(READY_TEXT)).toBeVisible({ timeout: 30_000 });
    await expect(page.getByText(/\d+\s*%/)).toHaveCount(0);
    await expect(page.getByRole("textbox", { name: "This plan is approved." })).toBeDisabled();

    await log.getByRole("link", { name: "Back to Agents" }).click();
    await expect(page).toHaveURL(/\/agents$/);
    // a built agent is listed with the deployed agents, not deployed yet
    const row = page.getByRole("list", { name: "Agents you've deployed" }).getByRole("link", { name: new RegExp(PLAN_NAME) });
    await expect(row).toBeVisible();
    await expect(row).toContainText("Not deployed");
    await expect(page.getByRole("main").getByRole("list").getByRole("link")).toHaveCount(1);
  });
});

test("a request beyond the current level gets the decline, and no plan", async ({ page }) => {
  await emptyConversation(page);
  await send(page, "Build a voice agent that answers my phone and books appointments");
  const log = conversation(page);
  const caps: { can_build: string } = await (await page.request.get("/api/capabilities")).json();
  await expect(log.getByText(/^I can't build that yet\./)).toBeVisible();
  await expect(log.getByText("What I can build today:")).toBeVisible();
  await expect(log.locator("strong", { hasText: "What I can build today:" })).toBeVisible();
  await expect(log.getByRole("listitem").filter({ hasText: caps.can_build })).toBeVisible();
  await expect(log.getByRole("listitem").filter({ hasText: "Voice agents (a later release)" })).toBeVisible();
  await expect(log.getByText(/\*\*/)).toHaveCount(0);
  await expect(panel(page)).toHaveCount(0);
  await expect(log.getByRole("button", { name: "View plan" })).toHaveCount(0);
  await expect(chatBox(page)).toBeEnabled();
});

test("while a turn runs the composer is busy and Thinking… shows", async ({ page }) => {
  await emptyConversation(page);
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
  await emptyConversation(page);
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
  await emptyConversation(page);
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
  await emptyConversation(page);
  await send(page, "MOCK_CAP");
  // under the cap, a provider 429 reads as the generic error; either way, no crash
  await expect(conversation(page).getByText(/spending limit|Something went wrong on my side/)).toBeVisible();
  await expect(chatBox(page)).toBeEnabled();
});

test("double approve approves once", async ({ page }) => {
  await toPrd(page);
  const approvals: string[] = [];
  page.on("request", (r) => {
    if (r.method() === "POST" && /\/api\/projects\/[^/]+\/approve$/.test(r.url())) approvals.push(r.url());
  });
  await panel(page).getByRole("button", { name: "Approve" }).dblclick();
  await expect(buildCard(page)).toBeVisible();
  await expect(conversation(page).getByText(READY_TEXT)).toBeVisible({ timeout: 30_000 });
  await expect(buildCard(page)).toHaveCount(1);
  expect(approvals).toHaveLength(1);
  await expect(page.getByText("This plan is already approved.")).toHaveCount(0);
  const listed = await (await page.request.get("/api/projects")).json();
  expect(listed.map((p: { status: string }) => p.status)).toEqual(["ready"]);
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
  await expect(buildCard(page)).toBeVisible();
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
  await emptyConversation(page);
  await expect(page.getByRole("heading", { level: 1, name: "New agent" })).toBeVisible();
  await expect(page.getByRole("link", { name: "Back to AI employees" })).toHaveAttribute("href", "/agents");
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

for (const scheme of ["light", "dark"] as const) {
  test(`a11y building, ready and needs-attention conversations (${scheme})`, async ({ page }) => {
    await page.emulateMedia({ colorScheme: scheme });
    const slow = await approvedProject(page, "slow");
    await page.goto(`/agents/new/${slow}`);
    await expect(cases(page).getByRole("listitem").first()).toBeVisible({ timeout: 30_000 });
    await settle(page);
    await expectNoA11yViolations(page);
    await expect(conversation(page).getByText(READY_TEXT)).toBeVisible({ timeout: 30_000 });
    await settle(page);
    await expectNoA11yViolations(page);

    const failing = await approvedProject(page, "fail-once");
    await waitForStatus(page, failing, "build_failed");
    await page.goto(`/agents/new/${failing}`);
    await expect(buildCard(page).getByRole("button", { name: "Try again" })).toBeVisible();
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

test("New agent: templates fill the box, ?prompt pre-fills it, and starting opens the conversation", async ({ page }) => {
  await page.goto("/agents/new");
  await expect(page.getByRole("heading", { level: 1, name: "New agent" })).toBeVisible();
  await expect(page.getByRole("navigation", { name: "Breadcrumb" }).getByRole("link", { name: "AI employees" })).toHaveAttribute(
    "href",
    "/agents",
  );
  await expect(page.getByText(/^Describe work that repeats\./)).toBeVisible();
  await expect(page.getByRole("heading", { name: "What Zerolag builds" })).toBeVisible();
  await expect(page.getByText("An AI employee", { exact: true })).toBeVisible();
  await expect(page.getByText("A deployed agent", { exact: true })).toBeVisible();
  // opening the page makes nothing
  expect(await (await page.request.get("/api/projects")).json()).toHaveLength(0);

  const box = page.getByRole("textbox", { name: "Describe the work" });
  const template = page.getByRole("region", { name: "Start from a template" }).getByRole("button").first();
  await template.click();
  await expect(box).not.toHaveValue("");
  await expect(box).toBeFocused();
  // a template only fills the box: nothing starts until Enter
  await expect(page).toHaveURL(/\/agents\/new$/);

  await page.goto(`/agents/new?prompt=${encodeURIComponent(SUPPORT_PROMPT)}`);
  await expect(box).toHaveValue(SUPPORT_PROMPT);
  await box.press("Enter");
  await page.waitForURL(/\/agents\/new\/[^/?]+$/);
  await expect(conversation(page).getByText(SUPPORT_PROMPT)).toBeVisible();
  await expect(toneQuestion(page)).toBeVisible();
  await settle(page);
  await expectNoA11yViolations(page);
});

test.describe("the build", () => {
  test.setTimeout(90_000);

  test("approve → live stages → cases pass → Ready → Open agent shows the overview", async ({ page }) => {
    await toPrd(page, `${SUPPORT_PROMPT} ${mark("slow,flaky")}`);
    await panel(page).getByRole("button", { name: "Approve" }).click();
    const card = buildCard(page);
    await expect(card).toBeVisible();
    await expect(card.getByRole("heading", { name: "Building your agent" })).toBeVisible();
    await expect(stages(page).getByRole("listitem")).toHaveText(STAGES.map((s) => new RegExp(`^${s}`)));
    // live progress: the instructions finish while later stages still wait
    await expect(stages(page).getByRole("listitem").filter({ hasText: "Writing the agent's instructions" })).toContainText(
      "Completed",
      { timeout: 30_000 },
    );
    await expect(stages(page).getByRole("listitem").filter({ hasText: "Running test cases" })).toContainText("In progress", {
      timeout: 30_000,
    });
    // each case shows its input and its mark as it lands
    await expect(cases(page).getByRole("listitem").first()).toContainText("How long does shipping take?");
    await expect(cases(page).getByRole("listitem").first()).toContainText("Passed");

    await expect(card.getByText(READY_TEXT)).toBeVisible({ timeout: 30_000 });
    await expect(cases(page).getByRole("listitem")).toHaveCount(3);
    await expect(cases(page).getByRole("listitem").nth(1)).toContainText("Flaky");
    await expect(page.getByRole("textbox", { name: "This plan is approved." })).toBeDisabled();
    await expect(card.getByRole("link", { name: "Back to Agents" })).toHaveAttribute("href", "/agents");

    const id = page.url().split("/").at(-1)!;
    await card.getByRole("link", { name: "Open agent" }).click();
    // an agent opens on Try, with its latest build's test cases beside the session
    await expect(page).toHaveURL(new RegExp(`/agents/${id}/try$`));
    await expect(page.getByRole("heading", { level: 1, name: PLAN_NAME })).toBeVisible();
    await expect(page.getByRole("button", { name: "Start a test session" })).toBeVisible();
    const results = page.getByRole("region", { name: "Test cases" });
    await expect(results).toContainText("3 of 3 passed");
    await expect(results.getByRole("listitem")).toHaveCount(3);
    await expect(results.getByRole("listitem").nth(0)).toContainText("Passed");
    await expect(results.getByRole("listitem").nth(1)).toContainText("Flaky");
    await expect(results.getByRole("listitem").nth(2)).toContainText("Give me a refund now");
    await expect(page.getByText("Customer Support Agent")).toHaveCount(0);

    const sections = page.getByRole("navigation", { name: "Agent sections" });
    await sections.getByRole("link", { name: "Setup", exact: true }).click();
    const about = page.getByRole("region", { name: "About this agent" });
    await expect(about).toContainText("Answers customers' common questions");
    await expect(about).toContainText("A chat agent");
    await expect(about).toContainText("Small model");
    await expect(about).toContainText("Fast and low-cost — a short, single-purpose job.");
    await expect(about).toContainText("Never promise refunds.");
    // Knowledge is built (Level 4): Setup holds the agent's documents, not a later-level panel
    await expect(page.getByRole("region", { name: "Knowledge it reads" })).toBeVisible();
    await expect(page.getByRole("heading", { name: /are coming in/ })).toHaveCount(0);

    await sections.getByRole("link", { name: "Runs", exact: true }).click();
    await expect(page.getByRole("heading", { name: "Deploy or start a test session to see runs." })).toBeVisible();
    await sections.getByRole("link", { name: "Deploy", exact: true }).click();
    await expect(page.getByRole("heading", { name: "Deploy your agent" })).toBeVisible();
    await expect(page.getByText("Arrives in the next update")).toHaveCount(0);
  });

  test("a failing build shows Needs attention; Try again builds it", async ({ page }) => {
    await toPrd(page, `${SUPPORT_PROMPT} ${mark("fail-once")}`);
    await panel(page).getByRole("button", { name: "Approve" }).click();
    const card = buildCard(page);
    await expect(card.getByRole("heading", { name: "Your agent needs attention" })).toBeVisible({ timeout: 30_000 });
    await expect(card).toContainText("Some test cases still fail.");
    const failing = card.getByRole("list", { name: "Test cases" }).getByRole("listitem");
    await expect(failing.filter({ hasText: "Failed" })).toHaveCount(2);
    await expect(failing.first()).toContainText("How long does shipping take?");
    await expect(failing.first()).toContainText("The reply doesn't mention 'days'");
    await expect(page.getByText(READY_TEXT)).toHaveCount(0);

    const rebuild = page.waitForRequest((r) => /\/rebuild$/.test(r.url()));
    await card.getByRole("button", { name: "Try again" }).click();
    expect((await rebuild).headers()["content-type"]).toContain("application/json");
    await expect(card.getByRole("heading", { name: "Building your agent" })).toBeVisible();
    await expect(card.getByText(READY_TEXT)).toBeVisible({ timeout: 30_000 });
    await expect(card.getByText("Some test cases still fail.")).toHaveCount(0);
  });

  test("a failed package check shows which check, in plain words; Try again builds it", async ({ page }) => {
    await toPrd(page, `${SUPPORT_PROMPT} ${mark("bad-package")}`);
    await panel(page).getByRole("button", { name: "Approve" }).click();
    const card = buildCard(page);
    await expect(card.getByRole("heading", { name: "Your agent needs attention" })).toBeVisible({ timeout: 30_000 });
    await expect(card).toContainText("The agent didn't pass its checks.");
    const checks = card.getByRole("list", { name: "Checks that didn't pass" }).getByRole("listitem");
    await expect(checks).toHaveCount(1);
    await expect(checks.first()).toHaveText(
      "The instructions are complete: prompt.md still contains placeholder text ('TODO').",
    );
    await expect(card.getByText("still fail")).toHaveCount(0);

    await card.getByRole("button", { name: "Try again" }).click();
    await expect(card.getByText(READY_TEXT)).toBeVisible({ timeout: 30_000 });
    await expect(card.getByRole("list", { name: "Checks that didn't pass" })).toHaveCount(0);
  });

  test("a fix round says so, then the agent is ready", async ({ page }) => {
    const id = await approvedProject(page, "fix-round,slow");
    await page.goto(`/agents/new/${id}`);
    const card = buildCard(page);
    await expect(card.getByText("fixing them (fix 1 of 3)")).toBeVisible({ timeout: 30_000 });
    await expect(card.getByText(READY_TEXT)).toBeVisible({ timeout: 30_000 });
    expect((await (await page.request.get(`/api/projects/${id}/build`)).json()).round).toBe(1);
  });

  test("right after approve, before any progress, the card says the build is starting", async ({ page }) => {
    await toPrd(page);
    await page.route("**/api/projects/*/approve", async (route) => {
      const res = await route.fetch();
      const json = await res.json();
      await route.fulfill({ response: res, json: { ...json, build: null } });
    });
    let release!: () => void;
    const held = new Promise<void>((r) => (release = r));
    await page.route("**/api/projects/*/build", async (route) => {
      await held;
      await route.continue();
    });
    await panel(page).getByRole("button", { name: "Approve" }).click();
    await expect(buildCard(page).getByRole("heading", { name: "Starting the build…" })).toBeVisible();
    await expect(buildCard(page).getByRole("button", { name: "Build the agent" })).toHaveCount(0);
    release();
    await expect(buildCard(page).getByText(READY_TEXT)).toBeVisible({ timeout: 30_000 });
  });

  test("a reload mid-build shows the current progress, then Ready", async ({ page }) => {
    const id = await approvedProject(page, "slow");
    await page.goto(`/agents/new/${id}`);
    await expect(cases(page).getByRole("listitem").first()).toContainText("Passed", { timeout: 30_000 });
    expect((await (await page.request.get(`/api/projects/${id}/build`)).json()).status).toBe("building");
    await page.reload();
    // the progress is there at once, from the server: no restart, no empty state
    await expect(buildCard(page).getByRole("heading", { name: "Building your agent" })).toBeVisible();
    await expect(stages(page).getByRole("listitem").filter({ hasText: "Checking the package" })).toContainText("Completed");
    await expect(cases(page).getByRole("listitem").first()).toContainText("How long does shipping take?");
    await expect(buildCard(page).getByText(READY_TEXT)).toBeVisible({ timeout: 30_000 });
  });

  test("Agents sections and filters: built, building, failed", async ({ page }) => {
    const ready = await approvedProject(page);
    const failed = await approvedProject(page, "fail-once");
    await waitForStatus(page, ready, "ready");
    await waitForStatus(page, failed, "build_failed");
    const building = await approvedProject(page, "slow");

    await page.goto("/agents");
    const deployed = page.getByRole("list", { name: "Agents you've deployed" }).getByRole("link");
    const progress = page.getByRole("list", { name: "In progress" }).getByRole("link");
    await expect(deployed).toHaveCount(1);
    await expect(deployed.first()).toHaveAttribute("href", `/agents/${ready}`);
    await expect(deployed.first()).toContainText("Not deployed");
    // its first version; no saved-test score until its saved tests have been run
    await expect(deployed.first()).toContainText("Saved tests: —");
    await expect(deployed.first()).not.toContainText(/\d+\/\d+/);
    await expect(deployed.first()).toContainText("v1");
    await expect(progress).toHaveCount(2);
    await expect(progress.nth(0)).toContainText("Building");
    await expect(progress.nth(1)).toContainText("Needs attention");
    await expect(progress.nth(0)).toHaveAttribute("href", `/agents/new/${building}`);
    await expect(progress.nth(1)).toHaveAttribute("href", `/agents/new/${failed}`);

    const filters = page.getByRole("radiogroup", { name: "Filter agents" });
    await filters.getByRole("radio", { name: "Needs you" }).click();
    await expect(deployed).toHaveCount(0);
    await expect(progress).toHaveCount(1);
    await expect(progress.first()).toContainText("Needs attention");
    await filters.getByRole("radio", { name: "Working" }).click();
    await expect(progress).toHaveCount(1);
    await expect(progress.first()).toContainText("Building");
    await filters.getByRole("radio", { name: "Drafts" }).click();
    await expect(deployed).toHaveCount(0);
    await expect(progress).toHaveCount(2);
  });
});
