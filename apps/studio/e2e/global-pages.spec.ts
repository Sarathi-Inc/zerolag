import { test, expect, expectNoA11yViolations } from "./fixtures";

// Usage and Settings → Model tokens are covered against the real API in usage.spec.ts and
// settings-tokens.spec.ts; these keep the layout checks for the global pages.
test("settings sections", async ({ page }) => {
  await page.goto("/settings");
  await expect(page.getByRole("heading", { name: "Appearance" })).toBeVisible();
  await expect(page.getByText("http://localhost:8000/gateway").first()).toBeVisible();
  await expect(page.getByRole("button", { name: "Copy gateway URL" })).toBeVisible();
  await page.getByRole("radio", { name: "Dark" }).click();
  await expect(page.locator("html")).toHaveClass(/dark/);
});

for (const path of ["/usage", "/settings", "/connections"]) {
  test(`no horizontal scroll at ${path}`, async ({ page }) => {
    await page.goto(path);
    await expect(page.getByRole("heading", { level: 1 })).toBeVisible();
    const over = await page.evaluate(() => document.documentElement.scrollWidth > document.documentElement.clientWidth);
    expect(over).toBe(false);
  });
  test(`a11y ${path}`, async ({ page }) => {
    await page.goto(path);
    await expect(page.getByRole("heading", { level: 1 })).toBeVisible();
    await expect(page.getByText(/No model calls yet|No model tokens yet|Your connections/).first()).toBeVisible();
    await expectNoA11yViolations(page);
  });
}

// Old addresses redirect: Connections moved, Templates became New agent's start, and the UI kit
// lives outside the signed-in shell.
test("/templates goes to New agent", async ({ page }) => {
  await page.goto("/templates");
  await expect(page).toHaveURL(/\/agents\/new(\/prj_[\w-]+)?$/);
});

test("/integrations goes to /connections", async ({ page }) => {
  await page.goto("/integrations");
  await expect(page).toHaveURL(/\/connections$/);
  await expect(page.getByRole("heading", { level: 1, name: "Connections" })).toBeVisible();
});

test("/integrations keeps an OAuth return's query", async ({ page }) => {
  await page.goto("/integrations?connected=gmail");
  // the flash shows, then the page drops the query from the address
  await expect(page.getByRole("status").filter({ hasText: "is connected." })).toBeVisible();
  await expect(page).toHaveURL(/\/connections$/);
});

test("/kit loads without the sidebar", async ({ page }) => {
  await page.goto("/kit");
  await expect(page.getByRole("heading", { level: 1, name: "Component kit" })).toBeVisible();
  await expect(page.getByTestId("sidebar")).toHaveCount(0);
  await expect(page.getByRole("navigation", { name: "Main" })).toHaveCount(0);
});

test("Approvals lists what is always allowed, for every agent", async ({ page }) => {
  await page.goto("/approvals");
  await expect(page.getByRole("heading", { name: "Always allowed", level: 2 })).toBeVisible();
  await expect(page.getByText("Nothing is always allowed.")).toBeVisible();
  await expectNoA11yViolations(page);
});
