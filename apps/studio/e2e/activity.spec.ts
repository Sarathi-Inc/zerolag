// A real agent's Activity (its own run history, read through Zerolag) and Versions (its plan
// versions). Agents run in-process in e2e (ZEROLAG_RUNTIME=inprocess, playwright.config.ts).
import { test, expect, expectNoA11yViolations } from "./fixtures";
import { request as playwrightRequest, type APIRequestContext } from "@playwright/test";
import { execFileSync } from "node:child_process";
import { builtProject, callAgent, deployedProject } from "./projects";

let outside: APIRequestContext;
test.beforeAll(async () => {
  outside = await playwrightRequest.newContext();
});
test.afterAll(async () => {
  await outside.dispose();
});

test.describe("Activity", () => {
  test.setTimeout(120_000);

  test("nothing running: an honest empty state that leads to Test and Deploy", async ({ page }) => {
    const id = await builtProject(page);
    await page.goto(`/agents/${id}/activity`);
    await expect(page.getByRole("heading", { name: "Deploy or start a test session to see runs." })).toBeVisible();
    await expect(page.getByText("Runs from a test session disappear when the session ends.")).toBeVisible();
    await expect(page.getByRole("main").getByRole("link", { name: "Start a test session" })).toHaveAttribute("href", `/agents/${id}/test`);
    await expect(page.getByRole("main").getByRole("link", { name: "Deploy the agent" })).toHaveAttribute("href", `/agents/${id}/deploy`);
  });

  test("a deployed agent's REST runs, a detail panel, and Load more", async ({ page }) => {
    const { id, key, rest } = await deployedProject(page);
    await callAgent(outside, rest, key, "How long does shipping take?");
    await callAgent(outside, rest, key, "Can I return a sale item?");

    // one run per page, so the cursor is exercised
    await page.route("**/api/projects/*/runs?*", (route) => {
      const url = new URL(route.request().url());
      url.searchParams.set("limit", "1");
      return route.fallback({ url: url.toString() });
    });
    await page.goto(`/agents/${id}/activity`);
    await expect(page.getByText("Deployed agent", { exact: true })).toBeVisible();
    const runs = page.getByRole("list", { name: "Runs" });
    await expect(runs.getByRole("listitem")).toHaveCount(1);
    await expect(runs.getByRole("listitem").first()).toContainText("Can I return a sale item?");
    await expect(runs.getByRole("listitem").first()).toContainText("Succeeded");
    await expect(runs.getByRole("listitem").first()).toContainText(/\d+ ms|\d+(\.\d)? s/);
    await expect(runs.getByRole("listitem").first()).toContainText(/\d+ tokens/);

    await page.getByRole("button", { name: "Load more" }).click();
    await expect(runs.getByRole("listitem")).toHaveCount(2);
    await expect(runs.getByRole("listitem").nth(1)).toContainText("How long does shipping take?");
    await expect(page.getByRole("button", { name: "Load more" })).toHaveCount(0);

    await runs.getByRole("button", { name: /How long does shipping take\?/ }).click();
    const panel = page.getByRole("dialog", { name: "Run details" });
    await expect(panel).toContainText("How long does shipping take?");
    await expect(panel).toContainText("Shipping usually takes 3 to 5 days.");
    await expect(panel).toContainText(/claude/i);
    await page.waitForFunction(() => document.getAnimations().every((a) => a.playState !== "running"));
    await expectNoA11yViolations(page);
    await page.keyboard.press("Escape");
    await expect(panel).toHaveCount(0);

    // the overview shows the latest runs too (full pages again)
    await page.unrouteAll();
    await page.getByRole("link", { name: "Overview" }).click();
    await expect(page).toHaveURL(new RegExp(`/agents/${id}$`));
    await expect(page.getByRole("list", { name: "Recent runs" }).getByRole("listitem")).toHaveCount(2);
  });

  test("a test session's runs, marked as such", async ({ page }) => {
    const id = await builtProject(page);
    expect((await page.request.post(`/api/projects/${id}/preview`, { data: {} })).ok()).toBe(true);
    await expect
      .poll(async () => (await (await page.request.get(`/api/projects/${id}/preview`)).json()).status, { timeout: 30_000 })
      .toBe("running");
    const sent = await page.request.post(`/api/projects/${id}/preview/runs`, { data: { input: "How long does shipping take?" } });
    expect(sent.ok()).toBe(true);
    await page.goto(`/agents/${id}/activity`);
    await expect(page.getByText("Test session", { exact: true })).toBeVisible();
    await expect(page.getByText("Runs from a test session disappear when the session ends.")).toBeVisible();
    await expect(page.getByRole("list", { name: "Runs" }).getByRole("listitem")).toHaveCount(1);
  });

  for (const theme of ["light", "dark"] as const) {
    test(`activity passes axe (${theme})`, async ({ page }) => {
      await page.addInitScript((t) => localStorage.setItem("zl-theme", t), theme);
      const { id, key, rest } = await deployedProject(page);
      await callAgent(outside, rest, key, "How long does shipping take?");
      await page.goto(`/agents/${id}/activity`);
      await expect(page.getByRole("list", { name: "Runs" }).getByRole("listitem")).toHaveCount(1);
      const overflow = await page.evaluate(() => document.scrollingElement!.scrollWidth - document.scrollingElement!.clientWidth);
      expect(overflow, "no horizontal scroll").toBeLessThanOrEqual(0);
      await expectNoA11yViolations(page);
    });
  }
});

test.describe("Versions", () => {
  test.setTimeout(90_000);

  test("v2 is current with what changed; v1 below; both with their state", async ({ page }) => {
    const id = await builtProject(page, { formal: true });
    await page.goto(`/agents/${id}/versions`);
    const list = page.getByRole("list", { name: "Versions" });
    await expect(list.getByRole("listitem")).toHaveCount(2);
    const v2 = list.getByRole("listitem").first();
    await expect(v2).toContainText("v2");
    await expect(v2).toContainText("Current");
    await expect(v2).toContainText("Changed: Tone");
    await expect(v2).toContainText(/Approved/);
    await expect(v2).toContainText("3 of 3 tests passed");
    const v1 = list.getByRole("listitem").nth(1);
    await expect(v1).toContainText("v1");
    await expect(v1).toContainText("First plan");
    await expect(v1).toContainText("Not approved");
    await expect(v1).not.toContainText("Current");
    await expectNoA11yViolations(page);

    await page.getByRole("link", { name: "Overview" }).click();
    await expect(page.getByRole("region", { name: "Version" })).toContainText("v2");
  });

  test("an agent on an old template can be rebuilt on the latest one", async ({ page }) => {
    const id = await builtProject(page);
    // Age the stored package's stamp (no API for it): this agent now looks built on template 0.9.
    execFileSync("psql", [
      "postgresql://zerolag:zerolag@localhost:5432/zerolag_e2e",
      "-c",
      `UPDATE build_files SET content = regexp_replace(content, 'chat@[0-9.]+', 'chat@0.9')
       WHERE path = 'agent.yaml' AND build_id = (SELECT id FROM builds WHERE project_id = '${id}' ORDER BY created_at DESC LIMIT 1)`,
    ]);
    await page.goto(`/agents/${id}/versions`);
    await expect(page.getByText("Built on template 0.9.")).toBeVisible();
    await expectNoA11yViolations(page);
    await page.getByRole("button", { name: "Rebuild on the latest template" }).click();
    await expect(page.getByText("Tasks still running will be stopped.")).toBeVisible();
    await expect(page.getByRole("button", { name: "Rebuild on the latest template" })).toHaveCount(0, { timeout: 60_000 });
    await expect(page.getByText("A newer template is available")).toHaveCount(0);
  });
});
