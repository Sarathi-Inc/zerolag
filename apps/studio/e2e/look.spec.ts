import { expectNoA11yViolations, test, expect } from "./fixtures";

// The Studio wears the landing page's palette and type (stage 1 of the redesign).
for (const [scheme, background, color] of [
  ["light", "rgb(252, 252, 252)", "rgb(17, 17, 18)"],
  ["dark", "rgb(23, 23, 26)", "rgb(243, 243, 244)"],
] as const) {
  test(`paper and ink, ${scheme}`, async ({ page }) => {
    await page.emulateMedia({ colorScheme: scheme });
    await page.goto("/home");
    const body = page.locator("body");
    await expect(body).toHaveCSS("background-color", background);
    await expect(body).toHaveCSS("color", color);
  });
}

test("type is the landing's", async ({ page }) => {
  await page.goto("/home");
  const font = await page.locator("body").evaluate((el) => getComputedStyle(el).fontFamily);
  expect(font).not.toContain("Geist");
  expect(font).toContain("landingSans");
});

const MAIN_PAGES = ["/home", "/agents", "/approvals", "/knowledge", "/memory", "/connections", "/usage", "/settings"];

test.describe("main pages pass axe in both themes", () => {
  for (const scheme of ["light", "dark"] as const) {
    for (const path of MAIN_PAGES) {
      test(`${path} (${scheme})`, async ({ page }) => {
        await page.emulateMedia({ colorScheme: scheme });
        await page.goto(path);
        await expect(page.locator("main h1").first()).toBeVisible();
        await page.waitForLoadState("networkidle");
        await expectNoA11yViolations(page);
        // and nothing scrolls sideways on a phone
        await page.setViewportSize({ width: 390, height: 844 });
        await expect
          .poll(() => page.evaluate(() => document.documentElement.scrollWidth <= window.innerWidth))
          .toBe(true);
      });
    }
  }
});
