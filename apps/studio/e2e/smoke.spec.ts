import { test, expect, expectNoA11yViolations } from "./fixtures";

test("home renders with the product name", async ({ page }) => {
  await page.goto("/");
  await expect(page.getByText("zerolag Agent Studio").first()).toBeVisible();
});

test("body uses the light tokens", async ({ page }) => {
  await page.emulateMedia({ colorScheme: "light" });
  await page.goto("/");
  const body = page.locator("body");
  await expect(body).toHaveCSS("background-color", "rgb(250, 250, 248)");
  await expect(body).toHaveCSS("color", "rgb(31, 32, 39)");
  const font = await body.evaluate((el) => getComputedStyle(el).fontFamily);
  expect(font).toContain("Geist");
});

test("stored dark theme applies before paint", async ({ page }) => {
  await page.addInitScript(() => localStorage.setItem("zl-theme", "dark"));
  await page.goto("/", { waitUntil: "domcontentloaded" });
  await expect(page.locator("html")).toHaveClass(/dark/);
  await expect(page.locator("body")).toHaveCSS("background-color", "rgb(20, 20, 22)");
});

test("no a11y violations on home", async ({ page }) => {
  await page.goto("/");
  await expectNoA11yViolations(page);
});
