import { test, expect, expectNoA11yViolations } from "./fixtures";

test("home renders with the product name", async ({ page }) => {
  await page.goto("/");
  await expect(page.getByRole("link", { name: "Zerolag Agent Studio home" })).toBeVisible();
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
  await page.addInitScript(() => {
    localStorage.setItem("zl-theme", "dark");
    document.addEventListener("DOMContentLoaded", () => {
      (window as unknown as { __firstPaint: unknown }).__firstPaint = {
        className: document.documentElement.className,
        background: getComputedStyle(document.body).backgroundColor,
      };
    });
  });
  await page.goto("/", { waitUntil: "domcontentloaded" });
  await page.waitForFunction(() => "__firstPaint" in window);
  const first = await page.evaluate(
    () => (window as unknown as { __firstPaint: { className: string; background: string } }).__firstPaint,
  );
  expect(first.className).toContain("dark");
  expect(first.background).toBe("rgb(20, 20, 22)");
});

test("stored dark theme survives with app scripts blocked", async ({ page }) => {
  await page.route("**/_next/static/**/*.js", (route) => route.fulfill({ contentType: "application/javascript", body: "" }));
  await page.addInitScript(() => localStorage.setItem("zl-theme", "dark"));
  await page.goto("/", { waitUntil: "domcontentloaded" });
  await expect(page.locator("html")).toHaveClass(/dark/);
  await expect(page.locator("body")).toHaveCSS("background-color", "rgb(20, 20, 22)");
});

test("system dark preference renders dark with no stored theme", async ({ page }) => {
  await page.emulateMedia({ colorScheme: "dark" });
  await page.goto("/");
  await expect(page.locator("html")).toHaveClass(/dark/);
  await expect(page.locator("body")).toHaveCSS("background-color", "rgb(20, 20, 22)");
  await expectNoA11yViolations(page);
});

test("no a11y violations on home", async ({ page }) => {
  await page.goto("/");
  await expectNoA11yViolations(page);
});
