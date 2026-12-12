import { test, expect, expectNoA11yViolations } from "./fixtures";

// Usage and Settings → Model tokens are covered against the real API in usage.spec.ts and
// settings-tokens.spec.ts; these keep the layout checks for the global pages.
test("settings sections: profile, time zone, for developers; the theme is the sidebar switch", async ({ page }) => {
  await page.goto("/settings");
  for (const name of ["Profile", "Time zone", "For developers"]) {
    await expect(page.getByRole("heading", { level: 2, name })).toBeVisible();
  }
  await expect(page.getByRole("heading", { level: 3, name: "Model tokens", exact: true })).toBeVisible();
  await expect(page.getByRole("heading", { level: 3, name: "Use the gateway" })).toBeVisible();
  await expect(page.getByText("http://localhost:8000/gateway").first()).toBeVisible();
  await expect(page.getByRole("button", { name: "Copy gateway URL" })).toBeVisible();
  // Appearance is gone: the sidebar switch is the one theme control.
  await expect(page.getByRole("heading", { name: "Appearance" })).toHaveCount(0);
  await expect(page.getByRole("radiogroup", { name: "Theme" })).toHaveCount(0);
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
    await expect(page.getByText(/No model calls yet|No model tokens yet|App accounts/).first()).toBeVisible();
    await expectNoA11yViolations(page);
  });
}

test("Connections: app accounts first, Connect an app opens the catalogue", async ({ page }) => {
  await page.goto("/connections");
  await expect(page.getByRole("heading", { level: 2, name: "App accounts" })).toBeVisible();
  // Needs attention shows only when an account has expired or broken.
  await expect(page.getByRole("heading", { level: 2, name: "Needs attention" })).toHaveCount(0);
  await page.getByRole("button", { name: "Connect an app" }).click();
  const dialog = page.getByRole("dialog", { name: "Connect an app" });
  await expect(dialog).toBeVisible();
  await dialog.getByRole("button", { name: "Add a custom connection" }).click();
  await expect(page.getByRole("dialog", { name: "Add a custom connection" })).toBeVisible();
});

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

test("/browser goes to /connections, where website logins live", async ({ page }) => {
  await page.goto("/browser");
  await expect(page).toHaveURL(/\/connections$/);
  await expect(page.getByRole("heading", { level: 1, name: "Connections" })).toBeVisible();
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
