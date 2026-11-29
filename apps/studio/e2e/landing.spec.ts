import { test, expect, expectNoA11yViolations } from "./fixtures";

const isMobile = () => test.info().project.name === "mobile";
const isDesktop = () => test.info().project.name === "desktop";

test("landing matches the board copy", async ({ page }) => {
  await page.goto("/");
  await expect(page.getByText("Build • Automate • Deploy")).toBeVisible();
  const h1 = page.getByRole("heading", { level: 1 });
  await expect(h1).toHaveText("Build, customize and deploy AI employees in minutes");
  await expect(h1.getByText("AI employees")).toHaveCSS("color", "rgb(117, 102, 216)");
  await expect(
    page.getByText(
      "A conversational platform to create intelligent employees with knowledge, tools, browser use, memory and scheduling.",
    ),
  ).toBeVisible();
  await expect(page.getByRole("link", { name: /Get started free/ })).toBeVisible();
  await expect(page.getByRole("button", { name: /Watch demo/ })).toContainText("2 min");
  await expect(page.getByText("Prototype")).toHaveCount(0);
});

test("navigation", async ({ page }) => {
  test.skip(!isDesktop(), "nav collapses below 1024px");
  await page.goto("/");
  const nav = page.getByRole("navigation", { name: "Site" });
  await expect(nav.getByRole("link", { name: "Log in" })).toHaveAttribute("href", "/sign-in");
  await expect(nav.getByRole("link", { name: /Get started/ })).toHaveAttribute("href", "/sign-up");
  await expect(page.getByRole("link", { name: /Get started free/ })).toHaveAttribute("href", "/sign-up");
  await nav.getByRole("link", { name: "Pricing" }).click();
  await expect(page).toHaveURL(/#pricing$/);
  await expect(page.getByRole("heading", { name: "Free during the preview" })).toBeInViewport();
  await nav.getByRole("link", { name: "Log in" }).click();
  await expect(page).toHaveURL(/\/sign-in$/);
});

test("product dropdown links to sections", async ({ page }) => {
  test.skip(!isDesktop(), "desktop menus");
  await page.goto("/");
  await page.getByRole("navigation", { name: "Site" }).getByRole("button", { name: "Product" }).click();
  await page.getByRole("menuitem", { name: "Capabilities" }).click();
  await expect(page).toHaveURL(/#capabilities$/);
});

test("demo dialog", async ({ page }) => {
  await page.goto("/");
  const btn = page.getByRole("button", { name: /Watch demo/ });
  await btn.click();
  const dlg = page.getByRole("dialog");
  await expect(dlg.getByText("Demo video coming soon")).toBeVisible();
  await page.keyboard.press("Escape");
  await expect(dlg).toHaveCount(0);
  await expect(btn).toBeFocused();
});

test("capability strip", async ({ page }) => {
  await page.goto("/");
  const items = page.locator("#capabilities li");
  await expect(items).toHaveCount(6);
  await expect(items).toHaveText([
    "KnowledgeUse your data",
    "ToolsConnect anything",
    "Browser UseAct on websites",
    "SkillsReusable capabilities",
    "MemoryStay in context",
    "SchedulerRun automatically",
  ]);
  const cols = await items.evaluateAll((els) => new Set(els.map((e) => e.getBoundingClientRect().top)).size);
  expect(cols).toBe(isDesktop() ? 1 : isMobile() ? 3 : 2);
});

test("how it works and pricing", async ({ page }) => {
  await page.goto("/");
  await expect(page.locator("#how-it-works li")).toHaveCount(3);
  await expect(page.locator("#pricing").getByRole("link", { name: /Get started/ })).toHaveAttribute("href", "/sign-up");
  await expect(page.getByRole("contentinfo").getByText("Zerolag", { exact: true })).toBeVisible();
});

test("preview is decorative", async ({ page }) => {
  await page.goto("/");
  const preview = page.getByTestId("app-preview");
  await expect(preview).toHaveAttribute("aria-hidden", "true");
  await expect(preview).toHaveAttribute("inert", "");
  if (isDesktop()) {
    await expect(preview).toBeVisible();
    await expect(preview).toContainText("Customer Support Agent");
    await expect(preview).toContainText("Ready");
    await expect(preview).toContainText("View agent");
  } else {
    await expect(preview).toBeHidden();
  }
});

test("mobile nav", async ({ page }) => {
  test.skip(isDesktop(), "nav collapses below 1024px");
  await page.goto("/");
  await page.getByRole("button", { name: "Open menu" }).click();
  await page.getByRole("dialog").getByRole("link", { name: "Log in" }).click();
  await expect(page).toHaveURL(/\/sign-in$/);
});

test("no horizontal scroll", async ({ page }) => {
  await page.goto("/");
  const overflow = await page.evaluate(() => document.documentElement.scrollWidth - window.innerWidth);
  expect(overflow).toBeLessThanOrEqual(0);
});

for (const theme of ["light", "dark"]) {
  test(`a11y ${theme}`, async ({ page }) => {
    await page.addInitScript((t) => localStorage.setItem("zl-theme", t), theme);
    await page.goto("/");
    await expect(page.locator("html")).toHaveClass(theme === "dark" ? /dark/ : /^((?!dark).)*$/);
    await expectNoA11yViolations(page);
  });
}
