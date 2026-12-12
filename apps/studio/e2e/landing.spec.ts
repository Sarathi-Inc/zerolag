import { test, expect, expectNoA11yViolations } from "./fixtures";

// The landing is the public page: no account needed.
test.use({ signedIn: false });

const isDesktop = () => test.info().project.name === "desktop";

const GITHUB = "https://github.com/Sarathi-Inc/zerolag";

test("hero says what Zerolag promises", async ({ page }) => {
  await page.goto("/");
  await expect(page).toHaveTitle("Zerolag");
  await expect(page.getByRole("heading", { level: 1 })).toHaveText("Work you can hand over and stop checking.");
  await expect(
    page.getByText(
      "Self-evolving AI employees that prove every change on your own work before it goes live, and get better only with your approval.",
    ),
  ).toBeVisible();
  await expect(page.locator(".badge > span")).toHaveText(["Tested", "Improving", "Yours"]);
  const hero = page.locator(".hero");
  await expect(hero.getByRole("link", { name: "Get started" })).toHaveAttribute("href", "/sign-up");
  await expect(hero.getByRole("link", { name: "See how it learns" })).toHaveAttribute("href", "#proof");
  await expect(page.getByRole("link", { name: "Zerolag on GitHub" })).toHaveAttribute("href", GITHUB);
  await expect(hero.getByText("Example workspace")).toBeVisible();
});

test("Chittansh strip links to chittansh.com", async ({ page }) => {
  await page.goto("/");
  const strip = page.getByRole("link", { name: /Zerolag is a Chittansh AI project/ });
  await expect(strip).toBeVisible();
  await expect(strip).toHaveAttribute("href", "https://chittansh.com");
});

test("nav goes to sign-up, sign-in and the sections", async ({ page }) => {
  await page.goto("/");
  const nav = page.getByRole("banner");
  await expect(nav.getByRole("link", { name: "Get started" })).toHaveAttribute("href", "/sign-up");
  // Sign in stays reachable at every width (GitHub's button gives way on phones instead).
  await expect(nav.getByRole("link", { name: "Sign in" })).toBeVisible();
  await expect(nav.getByRole("link", { name: "Sign in" })).toHaveAttribute("href", "/sign-in");
  test.skip(!isDesktop(), "section links collapse on smaller screens");
  await nav.getByRole("navigation", { name: "Sections" }).getByRole("link", { name: "How it learns" }).click();
  await expect(page).toHaveURL(/#proof$/);
  await nav.getByRole("link", { name: "Sign in" }).click();
  await expect(page).toHaveURL(/\/sign-in$/);
});

test("external links open in a new tab", async ({ page }) => {
  await page.goto("/");
  const external = page.locator('.zl-landing a[href^="http"]');
  expect(await external.count()).toBeGreaterThanOrEqual(7);
  for (const link of await external.all()) {
    await expect(link).toHaveAttribute("target", "_blank");
    await expect(link).toHaveAttribute("rel", "noopener noreferrer");
  }
});

test("ladder climbs from asking to owning", async ({ page }) => {
  await page.goto("/");
  await expect(page.locator("#ladder ol > li")).toHaveCount(4);
  await expect(page.locator("#ladder").getByRole("heading", { level: 3 })).toHaveText(["Ask", "Know", "Do", "Own"]);
});

test("learning loop lights the part of the proposal each step makes", async ({ page }) => {
  await page.goto("/");
  const steps = page.locator("#proof").getByRole("button");
  await expect(steps).toHaveCount(5);
  const tests = page.locator('#proof [data-part="tests"]');
  await expect(async () => {
    await steps.nth(3).click();
    await expect(tests).toHaveClass(/\blit\b/, { timeout: 1000 });
  }).toPass();
  await expect(steps.nth(3)).toHaveAttribute("aria-pressed", "true");
  await expect(page.locator("#proof .part.lit")).toHaveCount(1);
  await expect(page.locator("#proof").getByRole("heading", { level: 3 })).toHaveText([
    "From your feedback",
    "Learned rules",
    "Saved tests",
  ]);
});

test("four promises", async ({ page }) => {
  await page.goto("/");
  await expect(page.locator("#promises").getByRole("heading", { level: 3 })).toHaveText([
    "Tested",
    "Improving",
    "Always on",
    "Yours",
  ]);
});

test("comparison table has a Zerolag column", async ({ page }) => {
  await page.goto("/");
  const table = page.locator("#compare").getByRole("table");
  await expect(table.getByRole("columnheader", { name: /^Zerolag/ })).toBeVisible();
  await expect(table.getByRole("row")).toHaveCount(6);
});

test("API, MCP and A2A tabs switch panels", async ({ page }) => {
  await page.goto("/");
  const own = page.locator("#own");
  await expect(own.getByRole("tab")).toHaveText(["API", "MCP", "A2A"]);
  await expect(own.getByRole("tabpanel")).toContainText("/v1/runs");
  const mcp = own.getByRole("tab", { name: "MCP" });
  await expect(async () => {
    await mcp.click();
    await expect(mcp).toHaveAttribute("aria-selected", "true", { timeout: 1000 });
  }).toPass();
  await expect(own.getByRole("tabpanel")).toContainText("mcpServers");
  await page.keyboard.press("ArrowRight");
  await expect(own.getByRole("tab", { name: "A2A" })).toBeFocused();
  await expect(own.getByRole("tabpanel")).toContainText("agent-card.json");
  await page.keyboard.press("ArrowRight");
  await expect(own.getByRole("tab", { name: "API" })).toBeFocused();
  await expect(own.getByRole("tabpanel")).toContainText("/v1/runs");
});

test("questions leaders ask", async ({ page }) => {
  await page.goto("/");
  const details = page.locator("#faq details");
  await expect(details).toHaveCount(5);
  await expect(details.first()).toHaveAttribute("open", "");
  await expect(details.nth(1)).not.toHaveAttribute("open", "");
});

test("closing and footer", async ({ page }) => {
  await page.goto("/");
  const closing = page.locator(".closing");
  await expect(closing.getByRole("link", { name: "Get started" })).toHaveAttribute("href", "/sign-up");
  await expect(closing.getByRole("link", { name: "View on GitHub" })).toHaveAttribute("href", GITHUB);
  await expect(page.getByRole("link", { name: "Book a call with the founders" })).toHaveAttribute(
    "href",
    "https://cal.com/sirisha-pudota/intro",
  );
  const footer = page.getByRole("contentinfo");
  await expect(footer).toContainText("© 2026 Chittansh AI Solutions Pvt Ltd.");
  await expect(footer.getByRole("link", { name: /Visit chittansh\.com/ })).toHaveAttribute("href", "https://chittansh.com");
  await expect(footer.getByRole("img", { name: "Chittansh" })).toBeVisible();
});

test("no horizontal scroll", async ({ page }) => {
  await page.goto("/");
  const overflow = await page.evaluate(() => document.documentElement.scrollWidth - window.innerWidth);
  expect(overflow).toBeLessThanOrEqual(0);
});

test("the hero line rotates", async ({ page }) => {
  await page.goto("/");
  const rebus = page.locator(".rebus");
  const first = await rebus.textContent();
  await expect(rebus).not.toHaveText(first ?? "", { timeout: 8000 });
});

test("reduced motion keeps the page still", async ({ page }) => {
  await page.emulateMedia({ reducedMotion: "reduce" });
  await page.goto("/");
  // React is attached once the tabs respond.
  const mcp = page.locator("#own").getByRole("tab", { name: "MCP" });
  await expect(async () => {
    await mcp.click();
    await expect(mcp).toHaveAttribute("aria-selected", "true", { timeout: 1000 });
  }).toPass();
  await page.evaluate(() => window.scrollTo(0, 0));
  const rebus = page.locator(".rebus");
  const typed = page.locator(".ask .typed");
  const before = { rebus: await rebus.textContent(), typed: await typed.textContent() };
  await page.waitForTimeout(4000);
  await expect(rebus).toHaveText(before.rebus ?? "");
  await expect(typed).toHaveText(before.typed ?? "");
  await expect(page.locator("#proof").getByRole("button").first()).toHaveAttribute("aria-pressed", "true");
});

for (const theme of ["light", "dark"]) {
  test(`a11y ${theme}`, async ({ page }) => {
    await page.addInitScript((t) => localStorage.setItem("zl-theme", t), theme);
    // Check the page at rest: mid-fade text is translucent and would fail contrast only while it animates.
    await page.emulateMedia({ reducedMotion: "reduce" });
    await page.goto("/");
    await expect(page.locator("html")).toHaveClass(theme === "dark" ? /dark/ : /^((?!dark).)*$/);
    await expectNoA11yViolations(page);
  });
}
