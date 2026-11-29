import { test, expect, expectNoA11yViolations } from "./fixtures";

/** The four Level 1 starter prompts (Global Constraints), in order. */
const TEMPLATES = ["Customer FAQ assistant", "Writing assistant", "Ticket classifier", "Meeting-notes summarizer"];
const FAQ_PROMPT_START = /^Build a customer FAQ assistant/;

test("home matches the board copy", async ({ page }) => {
  await page.goto("/home");
  await expect(page.getByText("AI EMPLOYEE BUILDER", { exact: true })).toBeVisible();
  await expect(
    page.getByRole("heading", { level: 1, name: "Build intelligent employees for your business" }),
  ).toBeVisible();
  await expect(
    page.getByText(
      "Describe what you need in plain English. I'll design, build, and deploy a production-ready AI employee for you.",
    ),
  ).toBeVisible();
  await expect(page.getByPlaceholder("What would you like to build?")).toBeVisible();
  for (const chip of ["Attach", "Knowledge", "Browser", "Skills", "Schedule"]) {
    await expect(page.getByRole("button", { name: chip, exact: true })).toBeVisible();
  }
  await expect(page.getByRole("heading", { name: "Get started with a template" })).toBeVisible();
  await expect(page.getByRole("link", { name: /View all/ })).toHaveAttribute("href", "/templates");
  const cards = page.getByRole("region", { name: "Get started with a template" }).getByRole("button");
  await expect(cards).toHaveCount(4);
  for (const [i, t] of TEMPLATES.entries()) await expect(cards.nth(i)).toContainText(t);
  await expect(page.getByRole("heading", { name: "Recent agents" })).toBeVisible();
  // a new account has no projects: no sample agents
  await expect(page.getByText("No agents yet — describe one above.")).toBeVisible();
  await expect(page.getByRole("link", { name: /Customer Support Agent/ })).toHaveCount(0);
});

test("recent agents are the person's projects, newest first", async ({ page }) => {
  const a = await (await page.request.post("/api/projects", { data: { prompt: "Build a writing assistant for emails" } })).json();
  const b = await (await page.request.post("/api/projects", { data: { prompt: "Build a ticket classifier" } })).json();
  await page.goto("/home");
  const rows = page.getByRole("list", { name: "Recent agents" }).getByRole("link");
  await expect(rows).toHaveCount(2);
  await expect(rows.nth(0)).toContainText("Build a ticket classifier");
  await expect(rows.nth(0)).toContainText("Draft");
  await expect(rows.nth(0)).toHaveAttribute("href", `/agents/new/${b.id}`);
  await expect(rows.nth(1)).toHaveAttribute("href", `/agents/new/${a.id}`);
  await rows.nth(1).click();
  await expect(page).toHaveURL(`/agents/new/${a.id}`);
  await expect(page.getByRole("log", { name: "Conversation" }).getByText("Build a writing assistant for emails")).toBeVisible();
});

test("composer is the focal point", async ({ page }) => {
  await page.goto("/home");
  const box = await page.getByPlaceholder("What would you like to build?").boundingBox();
  const vh = page.viewportSize()!.height;
  expect(box).not.toBeNull();
  expect(box!.y + box!.height).toBeLessThan(vh);
});

test("template card fills the composer", async ({ page }) => {
  await page.goto("/home");
  await page.getByRole("button", { name: /Meeting-notes summarizer/ }).click();
  await expect(page.getByPlaceholder("What would you like to build?")).toHaveValue(/meeting-notes summarizer/i);
});

test("the Templates page shows the four Level 1 prompts", async ({ page }) => {
  await page.goto("/templates");
  const cards = page.getByRole("main").getByRole("listitem");
  await expect(cards).toHaveCount(4);
  for (const t of TEMPLATES) await expect(cards.filter({ hasText: t })).toHaveCount(1);
  await expect(page.getByRole("heading", { name: "Chat agents" })).toBeVisible();
  await expect(page.getByRole("heading", { name: "Input → output" })).toBeVisible();
  for (const old of ["Research assistant", "Sales automation", "Report scheduler"]) {
    await expect(page.getByText(old)).toHaveCount(0);
  }
});

test("template fills the composer", async ({ page }) => {
  await page.goto("/templates");
  const card = page.getByRole("listitem").filter({ hasText: "Customer FAQ assistant" });
  await card.getByRole("link", { name: "Use template" }).click();
  await expect(page).toHaveURL(/\/home\?prompt=/);
  await expect(page.getByPlaceholder("What would you like to build?")).toHaveValue(FAQ_PROMPT_START);
});

test("submit starts a creation draft", async ({ page }) => {
  await page.goto("/home");
  const box = page.getByPlaceholder("What would you like to build?");
  await box.fill("An agent that triages my inbox");
  await box.press("Enter");
  await page.waitForURL(/\/agents\/new\/[\w-]+$/);
  await expect(page.getByRole("log", { name: "Conversation" }).getByText("An agent that triages my inbox")).toBeVisible();
});

test("composer keyboard rules", async ({ page }) => {
  await page.goto("/home");
  const box = page.getByPlaceholder("What would you like to build?");
  const send = page.getByRole("button", { name: "Send", exact: true });
  await expect(send).toBeDisabled();
  await box.fill("   ");
  await expect(send).toBeDisabled();
  await box.press("Enter");
  await page.waitForTimeout(300);
  await expect(page).toHaveURL(/\/home$/);
  await expect(box).toHaveValue("   ");

  await box.fill("line one");
  await box.press("Shift+Enter");
  await box.pressSequentially("line two");
  await expect(box).toHaveValue("line one\nline two");
  await expect(page).toHaveURL(/\/home$/);
  await expect(send).toBeEnabled();

  // Enter during IME composition must not send.
  await box.evaluate((el) => {
    const ev = new KeyboardEvent("keydown", { key: "Enter", bubbles: true, cancelable: true, isComposing: true });
    el.dispatchEvent(ev);
  });
  await page.waitForTimeout(300);
  await expect(page).toHaveURL(/\/home$/);
  await expect(box).toHaveValue("line one\nline two");

  // Auto-grow: many lines grow the box, capped at 8 lines.
  const h1 = (await box.boundingBox())!.height;
  await box.fill(Array.from({ length: 20 }, (_, i) => `l${i}`).join("\n"));
  const h2 = (await box.boundingBox())!.height;
  expect(h2).toBeGreaterThan(h1);
  expect(h2).toBeLessThanOrEqual(200);
});

test("agents list starts empty, with no sample agents", async ({ page }) => {
  await page.goto("/agents");
  await expect(page.getByText("No agents yet — describe one on Home")).toBeVisible();
  await expect(page.getByRole("link", { name: /Customer Support Agent/ })).toHaveCount(0);
  await page.getByRole("main").getByRole("link", { name: "Go to Home" }).click();
  await expect(page).toHaveURL(/\/home$/);
});

test("agents filter and search", async ({ page }) => {
  const draft = await (await page.request.post("/api/projects", { data: { prompt: "Build a writing assistant" } })).json();
  await page.request.post("/api/projects", { data: { prompt: "Build a support agent" } });
  await page.request.post("/api/projects/" + draft.id + "/messages", { data: { text: "Make it more formal" } });
  await page.goto("/agents");
  const rows = page.getByRole("list", { name: "Agents" }).getByRole("link");
  await expect(rows).toHaveCount(2);
  const filters = page.getByRole("radiogroup", { name: "Status" }).getByRole("radio");
  await expect(filters).toHaveCount(5);
  for (const [i, name] of ["All", "Draft", "Building", "Ready", "Needs attention"].entries()) {
    await expect(filters.nth(i)).toHaveAccessibleName(name);
  }
  await page.getByRole("radio", { name: "Ready" }).click();
  await expect(page.getByText("No agents match")).toBeVisible();
  await page.getByRole("radio", { name: "Draft" }).click();
  await expect(rows).toHaveCount(2);
  await page.getByRole("radio", { name: "All" }).click();
  await page.getByRole("searchbox", { name: "Search agents" }).fill("support");
  await expect(rows).toHaveCount(1);
  await expect(rows.first()).toContainText("Build a support agent");
  await page.getByRole("searchbox", { name: "Search agents" }).fill("zzz");
  await expect(page.getByText("No agents match")).toBeVisible();
});

for (const path of ["/home", "/templates", "/agents"]) {
  test(`a11y ${path}`, async ({ page }) => {
    await page.goto(path);
    await page.getByRole("heading", { level: 1 }).waitFor();
    await expectNoA11yViolations(page);
  });
}

test("H1 breaks as on the board", async ({ page }, info) => {
  test.skip(info.project.name !== "desktop", "desktop wrap only");
  await page.goto("/home");
  const a = await page.getByTestId("h1-first").boundingBox();
  const b = await page.getByTestId("h1-for").boundingBox();
  const h1 = await page.getByRole("heading", { level: 1 }).boundingBox();
  expect(b!.y).toBeGreaterThan(a!.y + 20);
  expect(h1!.height).toBeLessThan(44 * 1.1 * 2 + 8);
});
