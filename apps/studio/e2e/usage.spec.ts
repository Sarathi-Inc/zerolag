// The Usage page against the real metering: the builder's calls (scripted mock) are billed
// to the person and show up as "Building agents".
import { test, expect, expectNoA11yViolations } from "./fixtures";
import { builtProject, plannedProject } from "./projects";

test.describe("Usage", () => {
  test.setTimeout(90_000);

  test("a new account: zero spend, the cap, and an honest empty state", async ({ page }) => {
    await page.goto("/usage");
    await expect(page.getByRole("heading", { level: 1, name: "Usage" })).toBeVisible();
    const today = page.getByRole("region", { name: "Today" });
    await expect(today).toContainText(/\$0\.00 of \$\d+\.\d{2}/);
    await expect(today).toContainText("Resets at 00:00 UTC");
    await expect(page.getByRole("heading", { name: "No model calls yet" })).toBeVisible();
    await expect(page.getByRole("img", { name: /last 30 days/i })).toHaveCount(0);
  });

  test("a builder conversation's spend shows by day, model, source and agent", async ({ page }) => {
    await plannedProject(page);
    const report = await (await page.request.get("/api/usage?days=30")).json();
    expect(report.totals.calls).toBeGreaterThan(0);

    await page.goto("/usage");
    const today = page.getByRole("region", { name: "Today" });
    await expect(today).toContainText(/\$0\.\d{2,4} of \$\d+\.\d{2}/);
    await expect(today.getByRole("progressbar", { name: "Spent today" })).toBeVisible();

    const chart = page.getByRole("img", { name: /last 30 days/i });
    await expect(chart).toBeVisible();
    await expect(chart.locator("rect[data-bar]")).toHaveCount(30);

    const sources = page.getByRole("table", { name: "By source" });
    await expect(sources.getByRole("row").filter({ hasText: "Building agents" })).toContainText(/\d+ calls?/);
    for (const label of ["Test sessions", "Deployed agents", "Your API tokens"]) {
      await expect(sources.getByRole("row").filter({ hasText: label })).toContainText("$0.00");
    }
    await expect(page.getByRole("table", { name: "By agent" }).getByRole("row").filter({ hasText: "Building agents" })).toBeVisible();
    const models = page.getByRole("table", { name: "By model" });
    await expect(models.getByRole("row").nth(1)).toContainText(/Claude/);
    await expect(models.getByRole("row").nth(1)).toContainText(/in/);
    await expect(page.getByText("Arrives in the next update")).toHaveCount(0);
  });

  test("a deployed or tested agent's calls are billed to it by name", async ({ page }) => {
    const id = await builtProject(page);
    const { title } = await (await page.request.get(`/api/projects/${id}`)).json();
    await page.goto("/usage");
    // the build's test cases run the agent through a preview token: they count for the agent
    const row = page.getByRole("table", { name: "By agent" }).getByRole("row").filter({ hasText: title });
    await expect(row).toBeVisible();
    await expect(row.getByRole("link", { name: title })).toHaveAttribute("href", `/agents/${id}`);
  });

  for (const theme of ["light", "dark"] as const) {
    test(`usage passes axe with data and empty (${theme})`, async ({ page }) => {
      await page.addInitScript((t) => localStorage.setItem("zl-theme", t), theme);
      await page.goto("/usage");
      await expect(page.getByRole("heading", { name: "No model calls yet" })).toBeVisible();
      await expectNoA11yViolations(page);
      await plannedProject(page);
      await page.reload();
      await expect(page.getByRole("img", { name: /last 30 days/i })).toBeVisible();
      const overflow = await page.evaluate(() => document.scrollingElement!.scrollWidth - document.scrollingElement!.clientWidth);
      expect(overflow, "no horizontal scroll").toBeLessThanOrEqual(0);
      await expectNoA11yViolations(page);
    });
  }
});

test("no Prototype tag on any screen a real user reaches", async ({ page }) => {
  test.setTimeout(90_000);
  const id = await builtProject(page);
  for (const path of [
    "/home",
    "/agents",
    "/templates",
    "/integrations",
    "/usage",
    "/settings",
    `/agents/${id}`,
    `/agents/${id}/test`,
    `/agents/${id}/activity`,
    `/agents/${id}/versions`,
    `/agents/${id}/deploy`,
  ]) {
    await page.goto(path);
    await expect(page.locator("h1").first()).toBeVisible();
    // every read has settled, so loaded content (not only skeletons) is judged
    await page.waitForLoadState("networkidle");
    await expect(page.locator("[aria-busy=true]")).toHaveCount(0);
    await expect(page.getByText(/prototype|sample data/i), path).toHaveCount(0);
    await expect(page.getByText("Arrives in the next update"), path).toHaveCount(0);
  }
  // nor the sample notifications or a sample workspace
  await page.getByRole("button", { name: "Notifications" }).click();
  await expect(page.getByRole("dialog")).toContainText("You're all caught up.");
  await expect(page.getByText(/Aankit/)).toHaveCount(0);
});
