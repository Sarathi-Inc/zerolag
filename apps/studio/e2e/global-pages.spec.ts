import { test, expect, expectNoA11yViolations } from "./fixtures";

test("token shown once", async ({ page }) => {
  await page.goto("/settings");
  await page.getByRole("button", { name: "Create token" }).click();
  const dialog = page.getByRole("dialog");
  await dialog.getByLabel("Token name").fill("laptop");
  await dialog.getByRole("button", { name: "Create token" }).click();
  await expect(dialog.getByText("You won't see this again")).toBeVisible();
  const plaintext = (await dialog.locator("code").innerText()).trim();
  expect(plaintext).toMatch(/^zlm_/);
  await dialog.getByRole("button", { name: "Done" }).click();
  await expect(page.getByRole("dialog")).toHaveCount(0);
  await expect(page.getByText(plaintext)).toHaveCount(0);
  const row = page.getByRole("row").filter({ hasText: /laptop/ });
  await expect(row).toBeVisible();
  await expect(row).toContainText(plaintext.slice(0, 12));
  expect(await page.content()).not.toContain(plaintext);
});

test("revoke needs confirmation", async ({ page }) => {
  await page.goto("/settings");
  const row = page.getByRole("row").filter({ hasText: "Laptop" });
  await row.getByRole("button", { name: "Revoke" }).click();
  await page.getByRole("alertdialog").getByRole("button", { name: "Cancel" }).click();
  await expect(row.getByText("Revoked")).toHaveCount(0);
  await expect(row.getByRole("button", { name: "Revoke" })).toBeVisible();
  await row.getByRole("button", { name: "Revoke" }).click();
  await page.getByRole("alertdialog").getByRole("button", { name: "Revoke token" }).click();
  await expect(row.getByText("Revoked")).toBeVisible();
});

test("settings sections", async ({ page }) => {
  await page.goto("/settings");
  await expect(page.getByRole("main").getByText("Aankit Roy")).toBeVisible();
  await expect(page.getByRole("heading", { name: "Appearance" })).toBeVisible();
  await expect(page.getByText("http://localhost:8000/gateway")).toBeVisible();
  await expect(page.getByRole("button", { name: "Copy gateway URL" })).toBeVisible();
  await page.getByRole("radio", { name: "Dark" }).click();
  await expect(page.locator("html")).toHaveClass(/dark/);
});

test("usage numbers", async ({ page }) => {
  await page.goto("/usage");
  await expect(page.getByText("$0.42 of $5.00")).toBeVisible();
  await expect(page.getByText(/Resets at 00:00 UTC/)).toBeVisible();
  const chart = page.getByRole("img", { name: /last 7 days/i });
  await expect(chart).toBeVisible();
  await expect(chart.locator("rect[data-bar]")).toHaveCount(7);
  if (test.info().project.name === "desktop") {
    const size = await chart.locator("text").last().evaluate((el) => parseFloat(getComputedStyle(el).fontSize));
    expect(size).toBeLessThanOrEqual(13);
  }
  await expect(page.getByRole("heading", { name: "By model" })).toBeVisible();
  await expect(page.getByRole("heading", { name: "By agent" })).toBeVisible();
  await expect(page.getByText("Claude Sonnet").first()).toBeVisible();
  await expect(page.getByText("Customer Support Agent").first()).toBeVisible();
});

test("integration connect", async ({ page }) => {
  await page.goto("/integrations");
  for (const n of ["Gmail", "Slack", "Shopify", "Notion", "Postgres", "Webhook", "MCP server", "Google Drive", "HubSpot", "Stripe"]) {
    await expect(page.getByRole("listitem").filter({ hasText: n }).first()).toBeVisible();
  }
  const card = page.getByRole("listitem").filter({ hasText: "Slack" });
  await card.getByRole("button", { name: "Connect" }).click();
  await page.getByRole("dialog").getByRole("button", { name: "Authorize" }).click();
  await expect(card.getByText("Connected")).toBeVisible();
  await page.getByPlaceholder("Search integrations").fill("sto");
  await expect(page.getByRole("listitem").filter({ hasText: "Stripe" })).toBeVisible();
  await expect(page.getByRole("listitem").filter({ hasText: "Slack" })).toHaveCount(0);
});

for (const path of ["/usage", "/settings", "/integrations"]) {
  test(`no horizontal scroll at ${path}`, async ({ page }) => {
    await page.goto(path);
    await expect(page.getByRole("heading", { level: 1 })).toBeVisible();
    const over = await page.evaluate(() => document.documentElement.scrollWidth > document.documentElement.clientWidth);
    expect(over).toBe(false);
  });
  test(`a11y ${path}`, async ({ page }) => {
    await page.goto(path);
    await expect(page.getByRole("heading", { level: 1 })).toBeVisible();
    await expect(page.getByText(/Claude Sonnet|Laptop|Gmail/).first()).toBeVisible();
    await expectNoA11yViolations(page);
  });
}
