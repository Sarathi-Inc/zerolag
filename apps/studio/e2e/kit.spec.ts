import { test, expect, expectNoA11yViolations } from "./fixtures";

const STATUSES: Record<string, string> = {
  connected: "Connected",
  enabled: "Enabled",
  active: "Active",
  draft: "Draft",
  processing: "Processing",
  indexed: "Indexed",
  syncing: "Syncing",
  needs_attention: "Needs attention",
  failed: "Failed",
  paused: "Paused",
  waiting: "Waiting",
  in_progress: "In progress",
  completed: "Completed",
};

test("kit shows all button variants", async ({ page }) => {
  await page.emulateMedia({ colorScheme: "light" });
  await page.goto("/kit");
  const scope = page.getByTestId("kit-light");
  for (const name of ["Primary", "Secondary", "Tertiary", "Delete"]) {
    await expect(scope.getByRole("button", { name, exact: true })).toBeVisible();
  }
  const primary = scope.getByRole("button", { name: "Primary", exact: true });
  await expect(primary).toHaveCSS("background-color", "rgb(117, 102, 216)");
  await expect(primary).toHaveCSS("border-radius", "10px");
});

test("status chips carry text", async ({ page }) => {
  await page.goto("/kit");
  const scope = page.getByTestId("kit-light");
  for (const [status, label] of Object.entries(STATUSES)) {
    const chip = scope.locator(`[data-status="${status}"]`);
    await expect(chip).toHaveText(label);
  }
});

test("copy snippet", async ({ page, context }) => {
  await context.grantPermissions(["clipboard-read", "clipboard-write"]);
  await page.goto("/kit");
  const scope = page.getByTestId("kit-light");
  await scope.getByRole("button", { name: "Copy code" }).first().click();
  await expect(page.getByText("Copied", { exact: true })).toBeVisible();
  const text = await page.evaluate(() => navigator.clipboard.readText());
  expect(text).toContain("curl");
});

test("kit has no a11y violations", async ({ page }) => {
  await page.goto("/kit");
  await expectNoA11yViolations(page);
});
