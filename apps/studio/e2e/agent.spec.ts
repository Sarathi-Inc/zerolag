import { test, expect, expectNoA11yViolations } from "./fixtures";

const SUPPORT = "/agents/customer-support-agent";
const LONG = "/agents/long-name-fixture";
const TABS = ["Overview", "Test", "Knowledge", "Tools", "Browser", "Skills", "Memory", "Schedule", "Activity", "Versions", "Deploy"];

const tablist = (page: import("@playwright/test").Page) => page.getByRole("navigation", { name: "Agent sections" });

test("tabs in order", async ({ page }) => {
  await page.goto(SUPPORT);
  await expect(tablist(page).getByRole("link")).toHaveText(TABS);
  await expect(tablist(page).getByRole("link", { name: "Overview" })).toHaveAttribute("aria-current", "page");
  const m = await tablist(page).evaluate((el) => ({ sw: el.scrollWidth, cw: el.clientWidth }));
  if (test.info().project.name === "mobile") {
    expect(m.sw).toBeGreaterThan(m.cw);
    const page_ = await page.evaluate(() => document.documentElement.scrollWidth - document.documentElement.clientWidth);
    expect(page_).toBeLessThanOrEqual(0);
  }
});

test("overview content", async ({ page }) => {
  await page.goto(SUPPORT);
  await expect(page.getByRole("heading", { level: 1, name: "Customer Support Agent" })).toBeVisible();
  await expect(page.getByText("Answers questions, checks orders, and escalates issues.")).toBeVisible();
  const caps = page.getByRole("region", { name: "Agent capabilities" });
  await expect(caps.getByRole("link")).toHaveCount(6);
  await expect(caps.getByRole("link", { name: /Knowledge/ })).toContainText("3 sources");
  await expect(caps.getByRole("link", { name: /Tools/ })).toContainText("6 integrations");
  await expect(caps.getByRole("link", { name: /Browser use/ })).toContainText("Web automation");
  await expect(caps.getByRole("link", { name: /Skills/ })).toContainText("4 skills");
  await expect(caps.getByRole("link", { name: /Memory/ })).toContainText("Persistent, user & agent");
  await expect(caps.getByRole("link", { name: /Scheduler/ })).toContainText("3 schedules");
  await expect(page.getByRole("list", { name: "Recent activity" }).getByRole("listitem")).toHaveCount(5);
  const ver = page.getByRole("region", { name: "Version" });
  await expect(ver.getByText("v3", { exact: true })).toBeVisible();
  await ver.getByRole("link", { name: "View versions" }).click();
  await expect(page).toHaveURL(`${SUPPORT}/versions`);
});

test("capability cards link", async ({ page }) => {
  await page.goto(SUPPORT);
  await page.getByRole("region", { name: "Agent capabilities" }).getByRole("link", { name: /Knowledge/ }).click();
  await expect(page).toHaveURL(`${SUPPORT}/knowledge`);
  await expect(tablist(page).getByRole("link", { name: "Knowledge" })).toHaveAttribute("aria-current", "page");
});

test("header actions", async ({ page, context }) => {
  await context.grantPermissions(["clipboard-read", "clipboard-write"]).catch(() => {});
  await page.goto(SUPPORT);
  await page.getByRole("button", { name: "Share" }).click();
  await expect(page.getByText("Link copied")).toBeVisible();
  await page.getByRole("button", { name: "More actions" }).click();
  await expect(page.getByRole("menuitem")).toHaveText(["Duplicate", "Pause", "Delete"]);
  await page.getByRole("menuitem", { name: "Delete" }).click();
  const dialog = page.getByRole("alertdialog");
  await expect(dialog.getByRole("heading", { name: "Delete this agent?" })).toBeVisible();
  await dialog.getByRole("button", { name: "Cancel" }).click();
  await expect(dialog).toHaveCount(0);
  await expect(page.getByRole("link", { name: "Deploy", exact: true }).first()).toHaveAttribute("href", `${SUPPORT}/deploy`);
  await page.getByRole("main").getByRole("link", { name: "Test", exact: true }).first().click();
  await expect(page).toHaveURL(`${SUPPORT}/test`);
});

test("pause updates the header status", async ({ page }) => {
  await page.goto(SUPPORT);
  await page.getByRole("button", { name: "More actions" }).click();
  await page.getByRole("menuitem", { name: "Pause" }).click();
  await expect(page.getByRole("main").getByText("Paused", { exact: true })).toBeVisible();
  await page.getByRole("button", { name: "More actions" }).click();
  await expect(page.getByRole("menuitem", { name: "Resume" })).toBeVisible();
});

test("last tab remembered", async ({ page }) => {
  await page.goto(`${SUPPORT}/knowledge`);
  await expect(tablist(page).getByRole("link", { name: "Knowledge" })).toHaveAttribute("aria-current", "page");
  await page.getByRole("link", { name: "Back to agents" }).click();
  await page.waitForURL(/\/agents$/);
  await page.getByRole("list", { name: "Agents" }).getByRole("link", { name: /Customer Support Agent/ }).click();
  await expect(page).toHaveURL(`${SUPPORT}/knowledge`);
  await expect(tablist(page).getByRole("link", { name: "Knowledge" })).toHaveAttribute("aria-current", "page");
  // choosing Overview explicitly is not redirected back
  await tablist(page).getByRole("link", { name: "Overview" }).click();
  await expect(page).toHaveURL(SUPPORT);
  await expect(page.getByRole("heading", { level: 2, name: "Agent capabilities" })).toBeVisible();
});

test("test playground", async ({ page }) => {
  await page.goto(`${SUPPORT}/test`);
  await expect(page.getByText("Test session · not visible to customers")).toBeVisible();
  const box = page.getByRole("textbox", { name: "Ask a follow-up question…" });
  await box.fill("What's your return policy?");
  await box.press("Enter");
  const log = page.getByRole("log", { name: "Test conversation" });
  await expect(log.getByText("What's your return policy?")).toBeVisible();
  await expect(log.getByText(/^Our return policy allows returns within 30 days of delivery/)).toBeVisible();
  const tool = log.getByRole("button", { name: /Tool: Search knowledge base/ });
  await expect(tool).toHaveAttribute("aria-expanded", "false");
  await expect(log.getByText('"query": "return policy"')).toHaveCount(0);
  await tool.click();
  await expect(tool).toHaveAttribute("aria-expanded", "true");
  await expect(log.getByText('"query": "return policy"')).toBeVisible();
  await expect(log.getByRole("list", { name: "Citations" }).getByText("Returns & Refund Policy.pdf")).toBeVisible();
  await expect(log.getByText("1.2s")).toBeVisible();

  await page.getByRole("button", { name: "Reset" }).click();
  await expect(log.getByText("What's your return policy?")).toHaveCount(0);
});

test("ask the builder to change this", async ({ page }) => {
  await page.goto(`${SUPPORT}/test`);
  const box = page.getByRole("textbox", { name: "Ask a follow-up question…" });
  await box.fill("Where is my order?");
  await box.press("Enter");
  await expect(page.getByRole("log", { name: "Test conversation" }).getByText(/couldn't find that/)).toBeVisible();
  await page.getByRole("button", { name: "Ask the builder to change this" }).click();
  const dialog = page.getByRole("dialog");
  await expect(dialog.getByRole("textbox", { name: "What should change?" })).toHaveValue(/Where is my order\?/);
  await dialog.getByRole("textbox").press("Enter");
  await page.waitForURL(/\/agents\/new\/[\w-]+$/);
});

test("long name truncates", async ({ page }) => {
  await page.goto(LONG);
  const h1 = page.getByRole("heading", { level: 1 });
  const full = (await h1.textContent())!;
  expect(full.length).toBe(120);
  const m = await h1.evaluate((el) => ({ sw: el.scrollWidth, cw: el.clientWidth }));
  expect(m.sw).toBeGreaterThan(m.cw);
  const overflow = await page.evaluate(() => document.documentElement.scrollWidth - document.documentElement.clientWidth);
  expect(overflow).toBeLessThanOrEqual(0);
  await expect(page.getByText("Draft", { exact: true }).first()).toBeVisible();
  await h1.hover();
  await expect(page.getByRole("tooltip")).toHaveText(full);
  await expect(tablist(page).getByRole("link")).toHaveCount(11);
});

test("long name stays out of Home's recent agents", async ({ page }) => {
  await page.goto("/home");
  await expect(page.getByRole("link", { name: /Customer Support Agent/ })).toBeVisible();
  await expect(page.getByRole("link", { name: /Long Name Fixture/ })).toHaveCount(0);
});

for (const theme of ["light", "dark"] as const) {
  for (const path of ["", "/test"]) {
    test(`a11y ${path || "overview"} ${theme}`, async ({ page }) => {
      await page.addInitScript((t) => localStorage.setItem("zl-theme", t), theme);
      await page.goto(`${SUPPORT}${path}`);
      if (theme === "dark") await expect(page.locator("html")).toHaveClass(/dark/);
      else await expect(page.locator("html")).not.toHaveClass(/dark/);
      if (path) {
        const box = page.getByRole("textbox", { name: "Ask a follow-up question…" });
        await box.fill("What's your return policy?");
        await box.press("Enter");
        await expect(page.getByText("1.2s")).toBeVisible();
        await page.getByRole("button", { name: /Tool: Search knowledge base/ }).click();
      } else {
        await expect(page.getByRole("heading", { name: "Agent capabilities" })).toBeVisible();
      }
      await page.waitForFunction(() => document.getAnimations().every((a) => a.playState !== "running"));
      await expectNoA11yViolations(page);
    });
  }
}
