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
    await expect(page.getByText(/No model calls yet|No model tokens yet|Right now Zerolag can build/).first()).toBeVisible();
    await expectNoA11yViolations(page);
  });
}
