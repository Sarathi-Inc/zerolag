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

test("dark primary button is white text on lavender", async ({ page }) => {
  await page.goto("/kit");
  const primary = page.getByTestId("kit-dark").getByRole("button", { name: "Primary", exact: true });
  await expect(primary).toHaveCSS("color", "rgb(255, 255, 255)");
  await expect(primary).toHaveCSS("background-color", "rgb(117, 102, 216)");
});

function parse(rgb: string): [number, number, number] {
  const m = rgb.match(/[\d.]+/g)!.map(Number);
  return [m[0], m[1], m[2]];
}
function lum([r, g, b]: [number, number, number]) {
  const f = (v: number) => {
    const c = v / 255;
    return c <= 0.03928 ? c / 12.92 : ((c + 0.055) / 1.055) ** 2.4;
  };
  return 0.2126 * f(r) + 0.7152 * f(g) + 0.0722 * f(b);
}
function contrast(a: string, b: string) {
  const [l1, l2] = [lum(parse(a)), lum(parse(b))].sort((x, y) => y - x);
  return (l1 + 0.05) / (l2 + 0.05);
}

for (const theme of ["light", "dark"] as const) {
  test(`control borders have 3:1 contrast (${theme})`, async ({ page }) => {
    await page.goto("/kit");
    const scope = page.getByTestId(`kit-${theme}`);
    const bg = await scope.evaluate((el) => getComputedStyle(el).backgroundColor);
    const radio = scope.getByRole("radio", { name: "MCP" });
    const input = scope.getByLabel("Agent name");
    const textarea = scope.getByLabel("Instructions");
    for (const el of [radio, input, textarea]) {
      const border = await el.evaluate((e) => getComputedStyle(e).borderTopColor);
      expect(contrast(border, bg)).toBeGreaterThanOrEqual(3);
    }
  });
}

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
