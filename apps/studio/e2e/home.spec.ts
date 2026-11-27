import { test, expect, expectNoA11yViolations } from "./fixtures";

const SUPPORT_PROMPT =
  "Build a customer support agent that can answer questions using our documentation, check order status and escalate complex issues to our support team.";

test("home matches the board copy", async ({ page }) => {
  await page.goto("/home");
  await expect(page.getByText("AGENT BUILDER", { exact: true })).toBeVisible();
  await expect(
    page.getByRole("heading", { level: 1, name: "Build intelligent agents for your business" }),
  ).toBeVisible();
  await expect(
    page.getByText(
      "Describe what you need in plain English. I'll design, build, and deploy a production-ready AI agent for you.",
    ),
  ).toBeVisible();
  await expect(page.getByPlaceholder("What would you like to build?")).toBeVisible();
  for (const chip of ["Attach", "Knowledge", "Tools", "Browser", "Skills", "Schedule"]) {
    await expect(page.getByRole("button", { name: chip, exact: true })).toBeVisible();
  }
  await expect(page.getByRole("heading", { name: "Get started with a template" })).toBeVisible();
  await expect(page.getByRole("link", { name: /View all/ })).toHaveAttribute("href", "/templates");
  for (const t of ["Customer support", "Research assistant", "Sales automation", "Report scheduler"]) {
    await expect(page.getByRole("button", { name: new RegExp(t) }).or(page.getByRole("link", { name: new RegExp(t) })).first()).toBeVisible();
  }
  await expect(page.getByRole("heading", { name: "Recent agents" })).toBeVisible();
  await expect(page.getByRole("link", { name: /Customer Support Agent/ })).toBeVisible();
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
  await page.getByRole("button", { name: /Research assistant/ }).click();
  await expect(page.getByPlaceholder("What would you like to build?")).toHaveValue(/research assistant/i);
});

test("template fills the composer", async ({ page }) => {
  await page.goto("/templates");
  const card = page.getByRole("listitem").filter({ hasText: "Customer support" });
  await card.getByRole("link", { name: "Use template" }).click();
  await expect(page).toHaveURL(/\/home\?prompt=/);
  await expect(page.getByPlaceholder("What would you like to build?")).toHaveValue(SUPPORT_PROMPT);
});

test("submit starts a creation draft", async ({ page }) => {
  // The route does not exist until Task 7: stub it so a 404 does not trip the console guard.
  await page.route(/\/agents\/new\/[\w-]+/, (route) =>
    route.fulfill({ status: 200, contentType: "text/html", body: "<!doctype html><title>stub</title>" }),
  );
  await page.goto("/home");
  const box = page.getByPlaceholder("What would you like to build?");
  await box.fill("An agent that triages my inbox");
  await box.press("Enter");
  // /agents/new/[draftId] is built in a later task; assert the URL only.
  await page.waitForURL(/\/agents\/new\/[\w-]+$/);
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

test("chips insert a hint", async ({ page }) => {
  await page.goto("/home");
  await page.getByRole("button", { name: "Knowledge", exact: true }).click();
  await expect(page.getByPlaceholder("What would you like to build?")).toHaveValue("Use my knowledge base: ");
});

test("agents filter and search", async ({ page }) => {
  await page.goto("/agents");
  await expect(page.getByRole("link", { name: /Customer Support Agent/ })).toBeVisible();
  await page.getByRole("radio", { name: "Draft" }).click();
  await expect(page.getByRole("link", { name: /Research Assistant/ })).toBeVisible();
  await expect(page.getByRole("link", { name: /Customer Support Agent/ })).toHaveCount(0);
  await expect(page.getByRole("list", { name: "Agents" }).getByRole("link")).toHaveCount(1);
  await page.getByRole("radio", { name: "All" }).click();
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
