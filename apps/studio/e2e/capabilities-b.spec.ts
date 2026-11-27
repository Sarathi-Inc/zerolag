import { test, expect, expectNoA11yViolations } from "./fixtures";
import type { Page } from "@playwright/test";

const SUPPORT = "/agents/customer-support-agent";
const RESEARCH = "/agents/research-assistant";
const TABS = ["memory", "schedule", "activity", "versions", "deploy"] as const;

const overflow = (page: Page) =>
  page.evaluate(() => document.documentElement.scrollWidth - document.documentElement.clientWidth);

test("deploy tabs", async ({ page, context }) => {
  await context.grantPermissions(["clipboard-read", "clipboard-write"]);
  await page.goto(`${SUPPORT}/deploy`);
  const card = page.getByRole("region", { name: "Use your agent" });
  const tabs = card.getByRole("tab");
  await expect(tabs).toHaveText(["API", "MCP", "A2A"]);
  const expected = {
    API: "http://localhost:8000/agents/customer-support-agent/v1/runs",
    MCP: "http://localhost:8000/agents/customer-support-agent/mcp",
    A2A: "http://localhost:8000/agents/customer-support-agent/.well-known/agent-card.json",
  };
  for (const name of ["API", "MCP", "A2A"] as const) {
    await card.getByRole("tab", { name }).click();
    const panel = card.getByRole("tabpanel");
    await expect(panel).toContainText(expected[name]);
    await expect(panel).toContainText("$AGENT_API_KEY");
    await panel.getByRole("button", { name: "Copy code" }).click();
    const copied = await page.evaluate(() => navigator.clipboard.readText());
    expect(copied).toContain(expected[name]);
    expect(copied).not.toMatch(/zlm_|sk-/);
  }
  await expect(page.locator("main")).not.toContainText(/zlm_|sk-/);
});

test("deploy card actions confirm", async ({ page }) => {
  await page.goto(`${SUPPORT}/deploy`);
  const dep = page.getByRole("region", { name: "Deployment" });
  await expect(dep).toContainText("Published and live");
  await expect(dep).toContainText("v3");
  await dep.getByRole("button", { name: "Roll back" }).click();
  const confirm = page.getByRole("alertdialog");
  await confirm.getByRole("button", { name: "Cancel" }).click();
  await expect(dep).toContainText("v3");
  await dep.getByRole("button", { name: "Roll back" }).click();
  await page.getByRole("alertdialog").getByRole("button", { name: "Roll back" }).click();
  await expect(page.getByText("Rolled back to v2")).toBeVisible();
  await expect(dep).toContainText("v2");
  await dep.getByRole("button", { name: "Update deployment" }).click();
  await page.getByRole("alertdialog").getByRole("button", { name: "Update deployment" }).click();
  await expect(page.getByText("Deployment updated")).toBeVisible();
});

test("deploy empty state", async ({ page }) => {
  await page.goto(`${RESEARCH}/deploy`);
  await expect(page.getByRole("heading", { name: "Your agent isn't deployed yet" })).toBeVisible();
  await page.getByRole("button", { name: "Deploy" }).first().click();
  await expect(page.getByText("Published and live")).toBeVisible();
  await expect(page.getByRole("heading", { name: "Your agent isn't deployed yet" })).toHaveCount(0);
  await expect(page.getByRole("region", { name: "Use your agent" })).toBeVisible();
});

test("metrics", async ({ page }) => {
  await page.goto(`${SUPPORT}/deploy`);
  const metrics = page.getByRole("list", { name: "Deployment metrics" });
  await expect(metrics).toContainText("Conversations");
  await expect(metrics).toContainText("12.4K");
  await expect(metrics).toContainText("Avg response time");
  await expect(metrics).toContainText("1.2s");
  await expect(metrics).toContainText("Error rate");
  await expect(metrics).toContainText("0.8%");
  await expect(page.locator("main")).not.toContainText("Resolution rate");
});

test("schedule shows timezone", async ({ page }) => {
  await page.goto(`${SUPPORT}/schedule`);
  const rows = page.getByRole("list", { name: "Schedules" }).getByRole("listitem");
  await expect(rows).toHaveCount(3);
  for (const row of await rows.all()) await expect(row).toContainText("Asia/Kolkata");
  await expect(rows.first()).toContainText("Next run");
  await expect(rows.first()).toContainText("Previous run");
  await expect(rows.first()).toContainText("Active");
  await page.getByRole("button", { name: "New schedule" }).click();
  const dialog = page.getByRole("dialog", { name: "New schedule" });
  await expect(dialog.getByRole("combobox", { name: "Timezone" })).toBeVisible();
  await expect(dialog.getByRole("combobox", { name: "Timezone" })).not.toBeEmpty();
});

test("schedule pause and create", async ({ page }) => {
  await page.goto(`${SUPPORT}/schedule`);
  const first = page.getByRole("list", { name: "Schedules" }).getByRole("listitem").first();
  await first.getByRole("button", { name: "Pause" }).click();
  await expect(first).toContainText("Paused");
  await first.getByRole("button", { name: "Enable" }).click();
  await expect(first).toContainText("Active");
  await first.getByRole("button", { name: /History/ }).click();
  await expect(first.getByRole("list", { name: "Run history" })).toBeVisible();
  await first.getByRole("button", { name: /History/ }).click();
  await page.getByRole("button", { name: "New schedule" }).click();
  const dialog = page.getByRole("dialog", { name: "New schedule" });
  await dialog.getByRole("textbox", { name: "Name" }).fill("Evening digest");
  await dialog.getByRole("button", { name: "Save schedule" }).click();
  await expect(page.getByRole("list", { name: "Schedules" }).getByRole("listitem")).toHaveCount(4);
  await expect(page.getByRole("listitem").filter({ hasText: "Evening digest" })).toBeVisible();
});

test("version restore confirms", async ({ page }) => {
  await page.goto(`${SUPPORT}/versions`);
  const list = page.getByRole("list", { name: "Versions" });
  await expect(list.getByRole("listitem")).toHaveCount(3);
  await list.getByRole("listitem").filter({ hasText: "v2" }).getByRole("button", { name: "Restore" }).click();
  const confirm = page.getByRole("alertdialog");
  await expect(confirm.getByRole("heading", { name: "Restore v2?" })).toBeVisible();
  await confirm.getByRole("button", { name: "Cancel" }).click();
  await expect(list.getByRole("listitem")).toHaveCount(3);
  await list.getByRole("listitem").filter({ hasText: "v2" }).getByRole("button", { name: "Restore" }).click();
  await page.getByRole("alertdialog").getByRole("button", { name: "Restore version" }).click();
  await expect(page.getByText("Restored v2 as a new version")).toBeVisible();
  await expect(list.getByRole("listitem")).toHaveCount(4);
  await expect(list.getByRole("listitem").first()).toContainText("v4");
});

test("activity filter", async ({ page }) => {
  await page.goto(`${SUPPORT}/activity`);
  const list = page.getByRole("list", { name: "Activity" });
  await expect(list.getByRole("listitem")).toHaveCount(5);
  await expect(page.getByRole("group", { name: "Filter activity" }).getByRole("button")).toHaveText([
    "All", "Runs", "Tools", "Browser", "Schedules", "Errors",
  ]);
  await page.getByRole("button", { name: "Errors" }).click();
  const rows = list.getByRole("listitem");
  await expect(rows).toHaveCount(1);
  for (const row of await rows.all()) await expect(row).toContainText("Failed");
  await rows.first().getByRole("button", { expanded: false }).click();
  await expect(rows.first()).toContainText("Retries: 1");
  await page.getByRole("button", { name: "Tools" }).click();
  await expect(list.getByRole("listitem")).toHaveCount(1);
});

test("memory delete confirms", async ({ page }) => {
  await page.goto(`${SUPPORT}/memory`);
  await expect(page.getByRole("region", { name: "Memory policy" })).toBeVisible();
  await expect(page.getByRole("combobox", { name: "Retention" })).toBeVisible();
  await expect(page.getByRole("combobox", { name: "Memory scope" })).toBeVisible();
  const list = page.getByRole("list", { name: "Memory entries" });
  await expect(list.getByRole("listitem")).toHaveCount(3);
  const row = list.getByRole("listitem").first();
  await row.getByRole("button", { name: /Delete/ }).click();
  const confirm = page.getByRole("alertdialog");
  await expect(confirm.getByRole("heading", { name: "Delete this memory?" })).toBeVisible();
  await confirm.getByRole("button", { name: "Cancel" }).click();
  await expect(list.getByRole("listitem")).toHaveCount(3);
  await row.getByRole("button", { name: /Delete/ }).click();
  await page.getByRole("alertdialog").getByRole("button", { name: "Delete memory" }).click();
  await expect(list.getByRole("listitem")).toHaveCount(2);
});

test("memory edit", async ({ page }) => {
  await page.goto(`${SUPPORT}/memory`);
  const row = page.getByRole("list", { name: "Memory entries" }).getByRole("listitem").first();
  await row.getByRole("button", { name: /Edit/ }).click();
  const box = row.getByRole("textbox", { name: "Memory text" });
  await box.fill("Prefers SMS.");
  await row.getByRole("button", { name: "Save" }).click();
  await expect(row).toContainText("Prefers SMS.");
});

test("empty states", async ({ page }) => {
  await page.goto(`${RESEARCH}/schedule`);
  await expect(page.getByRole("heading", { name: "No schedules yet" })).toBeVisible();
  await expect(page.getByRole("button", { name: "New schedule" }).last()).toBeVisible();
  await page.goto(`${RESEARCH}/tools`);
  await expect(page.getByRole("heading", { name: "Connect a tool" })).toBeVisible();
  await expect(page.getByRole("button", { name: "Add tool" })).toBeVisible();
});

const goTab = async (page: Page, name: string) =>
  page.getByRole("navigation", { name: "Agent sections" }).getByRole("link", { name, exact: true }).click();

test("restored version survives a tab switch", async ({ page }) => {
  await page.goto(`${SUPPORT}/versions`);
  const list = page.getByRole("list", { name: "Versions" });
  await list.getByRole("listitem").filter({ hasText: "v2" }).getByRole("button", { name: "Restore" }).click();
  await page.getByRole("alertdialog").getByRole("button", { name: "Restore version" }).click();
  await expect(list.getByRole("listitem")).toHaveCount(4);
  await goTab(page, "Deploy");
  await expect(page.getByRole("region", { name: "Deployment" })).toBeVisible();
  await goTab(page, "Versions");
  await expect(list.getByRole("listitem")).toHaveCount(4);
  await expect(list.getByRole("listitem").first()).toContainText("v4");
});

test("deleted memory and new schedule survive a tab switch", async ({ page }) => {
  await page.goto(`${SUPPORT}/memory`);
  const mem = page.getByRole("list", { name: "Memory entries" });
  await mem.getByRole("listitem").first().getByRole("button", { name: /Delete/ }).click();
  await page.getByRole("alertdialog").getByRole("button", { name: "Delete memory" }).click();
  await expect(mem.getByRole("listitem")).toHaveCount(2);
  await page.getByRole("combobox", { name: "Retention" }).click();
  await page.getByRole("option", { name: "7 days" }).click();
  await goTab(page, "Schedule");
  await page.getByRole("button", { name: "New schedule" }).click();
  const dialog = page.getByRole("dialog", { name: "New schedule" });
  await dialog.getByRole("textbox", { name: "Name" }).fill("Evening digest");
  await dialog.getByRole("button", { name: "Save schedule" }).click();
  const sch = page.getByRole("list", { name: "Schedules" });
  await expect(sch.getByRole("listitem")).toHaveCount(4);
  await goTab(page, "Memory");
  await expect(page.getByRole("list", { name: "Memory entries" }).getByRole("listitem")).toHaveCount(2);
  await expect(page.getByRole("combobox", { name: "Retention" })).toContainText("7 days");
  await goTab(page, "Schedule");
  await expect(sch.getByRole("listitem")).toHaveCount(4);
});

test("one-time schedule reopens as one-time and recomputes next run", async ({ page }) => {
  await page.goto(`${SUPPORT}/schedule`);
  await page.getByRole("button", { name: "New schedule" }).click();
  const dialog = page.getByRole("dialog", { name: "New schedule" });
  await dialog.getByRole("textbox", { name: "Name" }).fill("Launch day");
  await dialog.getByRole("combobox", { name: "Repeat" }).click();
  await page.getByRole("option", { name: "One time" }).click();
  await dialog.getByLabel("Date", { exact: true }).fill("2099-03-04");
  await dialog.getByLabel("Time", { exact: true }).fill("10:15");
  await dialog.getByRole("button", { name: "Save schedule" }).click();
  const row = page.getByRole("listitem").filter({ hasText: "Launch day" });
  await expect(row).toContainText("Once on 2099-03-04 at 10:15");
  await expect(row).toContainText("Wed 4 Mar");
  await row.getByRole("button", { name: "Edit Launch day" }).click();
  const edit = page.getByRole("dialog", { name: "Edit schedule" });
  await expect(edit.getByRole("combobox", { name: "Repeat" })).toContainText("One time");
  await expect(edit.getByLabel("Date", { exact: true })).toHaveValue("2099-03-04");
  await expect(edit.getByLabel("Time", { exact: true })).toHaveValue("10:15");
  await edit.getByLabel("Time", { exact: true }).fill("11:30");
  await edit.getByRole("button", { name: "Save schedule" }).click();
  await expect(row).toContainText("11:30");
});

test("deployment survives reload", async ({ page }) => {
  await page.goto(`${RESEARCH}/deploy`);
  await page.getByRole("button", { name: "Deploy" }).first().click();
  await expect(page.getByText("Published and live")).toBeVisible();
  await expect(page.getByRole("list", { name: "Deployment metrics" })).toContainText("—");
  await expect(page.getByRole("list", { name: "Deployment metrics" }).locator("svg")).toHaveCount(0);
  await page.reload();
  await expect(page.getByText("Published and live")).toBeVisible();
  await expect(page.getByRole("heading", { name: "Your agent isn't deployed yet" })).toHaveCount(0);
});

for (const tab of TABS) {
  test(`no horizontal scroll at mobile: ${tab}`, async ({ page }) => {
    await page.setViewportSize({ width: 390, height: 844 });
    await page.goto(`${SUPPORT}/${tab}`);
    await expect(page.getByRole("heading", { level: 2 }).first()).toBeVisible();
    expect(await overflow(page)).toBeLessThanOrEqual(0);
  });

  for (const theme of ["light", "dark"] as const) {
    test(`a11y ${tab} ${theme}`, async ({ page }) => {
      await page.addInitScript((t) => localStorage.setItem("zl-theme", t), theme);
      await page.goto(`${SUPPORT}/${tab}`);
      await expect(page.getByRole("heading", { level: 2 }).first()).toBeVisible();
      await page.waitForTimeout(250);
      await expectNoA11yViolations(page);
    });
  }
}
