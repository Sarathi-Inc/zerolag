import { test, expect, expectNoA11yViolations } from "./fixtures";

const TABS = [
  "",
  "/test",
  "/knowledge",
  "/tools",
  "/browser",
  "/skills",
  "/memory",
  "/schedule",
  "/activity",
  "/versions",
  "/deploy",
];

const ROUTES: string[] = [
  "/",
  "/home",
  "/sign-in",
  "/sign-up",
  "/onboarding",
  "/agents",
  "/agents/new",
  "/templates",
  "/integrations",
  "/usage",
  "/settings",
  "/kit",
  ...["customer-support-agent", "research-assistant"].flatMap((id) =>
    TABS.map((t) => `/agents/${id}${t}`),
  ),
];

const slug = (route: string) => (route === "/" ? "landing" : route.slice(1).replace(/\//g, "-"));

for (const theme of ["light", "dark"] as const) {
  for (const route of ROUTES) {
    test(`sweep ${route} (${theme})`, async ({ page }, info) => {
      await page.addInitScript((t) => localStorage.setItem("zl-theme", t), theme);
      await page.goto(route);
      if (route === "/agents/new") await page.waitForURL(/\/agents\/new\/[^/]+$/);
      await expect(page.locator("main, [role='main'], h1").first()).toBeVisible();
      await expect(page.locator("html")).toHaveClass(new RegExp(`\\b${theme}\\b`));
      // let streamed/animated content settle
      await page.waitForTimeout(400);

      const overflow = await page.evaluate(() => {
        const el = document.scrollingElement!;
        return el.scrollWidth - el.clientWidth;
      });
      expect(overflow, "no horizontal scroll").toBeLessThanOrEqual(0);

      await expectNoA11yViolations(page);

      await page.screenshot({
        path: `test-results/screens/${slug(route)}-${info.project.name}-${theme}.png`,
        fullPage: true,
      });
    });
  }
}
