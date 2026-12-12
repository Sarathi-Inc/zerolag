import { test, expect, expectNoA11yViolations } from "./fixtures";

test("home renders with the product name", async ({ page }) => {
  await page.goto("/");
  await expect(page.getByRole("link", { name: "Zerolag home" })).toBeVisible();
});

test("body uses the light tokens", async ({ page }) => {
  await page.emulateMedia({ colorScheme: "light" });
  await page.goto("/");
  const body = page.locator("body");
  await expect(body).toHaveCSS("background-color", "rgb(252, 252, 252)");
  await expect(body).toHaveCSS("color", "rgb(17, 17, 18)");
  const font = await body.evaluate((el) => getComputedStyle(el).fontFamily);
  expect(font).not.toContain("Geist");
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
  expect(first.background).toBe("rgb(23, 23, 26)");
});

test("stored dark theme survives with app scripts blocked", async ({ page }) => {
  await page.route("**/_next/static/**/*.js", (route) => route.fulfill({ contentType: "application/javascript", body: "" }));
  await page.addInitScript(() => localStorage.setItem("zl-theme", "dark"));
  await page.goto("/", { waitUntil: "domcontentloaded" });
  await expect(page.locator("html")).toHaveClass(/dark/);
  await expect(page.locator("body")).toHaveCSS("background-color", "rgb(23, 23, 26)");
});

// Axe scrolls through the landing page, so its sections start fading in mid-check (the
// scroll reveal): the a11y checks run with reduced motion, which turns the reveal off.
test("system dark preference renders dark with no stored theme", async ({ page }) => {
  await page.emulateMedia({ colorScheme: "dark", reducedMotion: "reduce" });
  await page.goto("/");
  await expect(page.locator("html")).toHaveClass(/dark/);
  await expect(page.locator("body")).toHaveCSS("background-color", "rgb(23, 23, 26)");
  await expectNoA11yViolations(page);
});

test("no a11y violations on home", async ({ page }) => {
  await page.emulateMedia({ reducedMotion: "reduce" });
  await page.goto("/");
  await expectNoA11yViolations(page);
});
