import { test, expect, expectNoA11yViolations } from "./fixtures";

const SUPPORT = "/agents/customer-support-agent";
const LONG = "/agents/long-name-fixture";
const TABS = ["Try", "Runs", "Learning", "Setup", "Deploy"];

const tablist = (page: import("@playwright/test").Page) => page.getByRole("navigation", { name: "Agent sections" });

test("tabs in order, opening on Try", async ({ page }) => {
  await page.goto(SUPPORT);
  await expect(page).toHaveURL(`${SUPPORT}/try`);
  await expect(tablist(page).getByRole("link")).toHaveText(TABS);
  await expect(tablist(page).getByRole("link", { name: "Try" })).toHaveAttribute("aria-current", "page");
  const overflow = await page.evaluate(() => document.documentElement.scrollWidth - document.documentElement.clientWidth);
  expect(overflow).toBeLessThanOrEqual(0);
});

test("setup of a sample agent", async ({ page }) => {
  await page.goto(`${SUPPORT}/setup`);
  await expect(page.getByRole("heading", { level: 1, name: "Customer Support Agent" })).toBeVisible();
  const about = page.getByRole("region", { name: "About this agent" });
  await expect(about.getByText("Answers questions, checks orders, and escalates issues.")).toBeVisible();
  // no spend glance or capability cards: Usage owns spend
  await expect(page.getByRole("region", { name: "Agent capabilities" })).toHaveCount(0);
});

test("learning and runs of a sample agent", async ({ page }) => {
  await page.goto(`${SUPPORT}/learning`);
  await expect(page.getByRole("list", { name: "Versions" }).getByText("v3", { exact: true })).toBeVisible();
  await page.goto(`${SUPPORT}/runs`);
  await expect(page.getByRole("list", { name: "Runs" }).getByRole("listitem").first()).toBeVisible();
});

test("old tab URLs open their new homes", async ({ page }) => {
  for (const [from, to] of [
    ["test", "try"],
    ["activity", "runs"],
    ["versions", "learning"],
    ["changes", "learning"],
    ["feedback", "learning"],
    ["knowledge", "setup"],
    ["tools", "setup"],
    ["memory", "setup"],
  ]) {
    await page.goto(`${SUPPORT}/${from}`);
    await expect(page).toHaveURL(`${SUPPORT}/${to}`);
  }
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
  await page.goto(`${SUPPORT}/setup`);
  await page.getByRole("main").getByRole("link", { name: "Try", exact: true }).first().click();
  await expect(page).toHaveURL(`${SUPPORT}/try`);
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
  await page.goto(`${SUPPORT}/setup`);
  await expect(tablist(page).getByRole("link", { name: "Setup" })).toHaveAttribute("aria-current", "page");
  await page.getByRole("link", { name: "Back to AI employees" }).click();
  await page.waitForURL(/\/agents$/);
  // sample agents are not listed; they are reached by URL
  await page.goto(SUPPORT);
  await expect(page).toHaveURL(`${SUPPORT}/setup`);
  await expect(tablist(page).getByRole("link", { name: "Setup" })).toHaveAttribute("aria-current", "page");
  // choosing Try explicitly is not redirected back
  await tablist(page).getByRole("link", { name: "Try" }).click();
  await expect(page).toHaveURL(`${SUPPORT}/try`);
});

test("test playground", async ({ page }) => {
  await page.goto(`${SUPPORT}/try`);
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
  await page.goto(`${SUPPORT}/try`);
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
  await expect(tablist(page).getByRole("link")).toHaveCount(5);
});

for (const theme of ["light", "dark"] as const) {
  for (const path of ["/setup", "/try"]) {
    test(`a11y ${path} ${theme}`, async ({ page }) => {
      await page.addInitScript((t) => localStorage.setItem("zl-theme", t), theme);
      await page.goto(`${SUPPORT}${path}`);
      if (theme === "dark") await expect(page.locator("html")).toHaveClass(/dark/);
      else await expect(page.locator("html")).not.toHaveClass(/dark/);
      if (path === "/try") {
        const box = page.getByRole("textbox", { name: "Ask a follow-up question…" });
        await box.fill("What's your return policy?");
        await box.press("Enter");
        await expect(page.getByText("1.2s")).toBeVisible();
        await page.getByRole("button", { name: /Tool: Search knowledge base/ }).click();
      } else {
        await expect(page.getByRole("heading", { level: 2, name: "About this agent" })).toBeVisible();
      }
      await page.waitForFunction(() => document.getAnimations().every((a) => a.playState !== "running"));
      await expectNoA11yViolations(page);
    });
  }
}
