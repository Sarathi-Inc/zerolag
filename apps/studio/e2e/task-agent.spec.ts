// A long-running (task) agent end to end: the builder plans a research task agent, its build
// runs whole tasks (one with a restart), and the Test tab runs tasks on the preview with live
// progress, Stop and "Simulate a restart". The mock (e2e/mock-anthropic.mjs) plays the builder,
// the agent's turns (update_plan → web_search → write_note → finish) and SearXNG.
import { test, expect, expectNoA11yViolations } from "./fixtures";
import type { Page } from "@playwright/test";

const TASK_PROMPT =
  "Build a long-running agent that researches open-source AI agent frameworks and writes a report with sources.";
const NAME = "Framework Report Writer";
const READY_TEXT = "Your agent is ready — every test case passed.";
const SOURCE = "https://example.org/agent-frameworks-2026";
const NOTE = "A round-up lists this year's open-source agent frameworks.";

const mark = () => `[zl:${Date.now().toString(36)}${Math.random().toString(36).slice(2, 8)}:]`;
const progress = (page: Page) => page.getByRole("region", { name: "Task progress" });
const taskBox = (page: Page) => page.getByRole("textbox", { name: "Task" });

async function startTask(page: Page, text: string) {
  await taskBox(page).fill(text);
  await page.getByRole("button", { name: "Start task" }).click();
}

test.setTimeout(240_000);

// Tagged @long-running: runs in its own one-worker project (playwright.config.ts), since the
// in-process runtime runs one task agent at a time (DBOS is one per process).
test(
  "a long-running agent: live progress, a cited report, Stop, leaving and coming back, and a restart",
  { tag: "@long-running" },
  async ({ page }) => {
    await page.goto("/agents/new");
    await page.waitForURL(/\/agents\/new\/[\w-]+$/);
    const box = page.getByPlaceholder("Message Zerolag…");
    await box.fill(`${TASK_PROMPT} ${mark()}`);
    await box.press("Enter");

    const prd = page.getByTestId("prd-panel");
    await expect(prd.getByRole("heading", { name: NAME })).toBeVisible();
    await expect(prd).toContainText("Long task");
    await prd.getByRole("button", { name: "Approve" }).click();
    const card = page.getByRole("log", { name: "Conversation" }).getByRole("region", { name: "Build" });
    await expect(card.getByText(READY_TEXT)).toBeVisible({ timeout: 150_000 });

    const id = page.url().split("/").at(-1)!;
    await page.goto(`/agents/${id}/test`);
    const playground = page.getByRole("region", { name: "Try your agent" });
    await expect(playground).toContainText("Test tasks stop after 15 minutes.");

    // 1. a task runs to its end: the checklist and the note show, then the report with its source.
    // In-process the agent's event stream arrives buffered (httpx's ASGI transport sends a
    // response only once it ends), so wait for the end before checking what it streamed.
    await startTask(page, "Which open-source agent frameworks came out recently?");
    const panel = progress(page);
    await expect(panel.getByText("Finished", { exact: true })).toBeVisible({ timeout: 120_000 });
    await expect(panel.getByRole("list", { name: "Plan" }).getByRole("listitem")).toHaveText([
      /Search for recent frameworks/,
      /Write the report/,
    ]);
    await expect(panel).toContainText(NOTE);
    await expect(panel).toContainText("Searched the web");
    const report = page.getByRole("region", { name: "Report" });
    await expect(report.getByRole("heading", { name: "Findings" })).toBeVisible();
    await expect(report.getByRole("link", { name: SOURCE })).toHaveAttribute("href", SOURCE);

    // 2. Stop cancels a running task
    await startTask(page, "[slow] What do open-source agent frameworks do about memory?");
    await expect(panel.getByText("Running", { exact: true })).toBeVisible({ timeout: 30_000 });
    await panel.getByRole("button", { name: "Stop" }).click();
    await expect(panel.getByText("Cancelled", { exact: true })).toBeVisible({ timeout: 30_000 });

    // 3. leave the tab while a task runs, come back to it, then restart the agent mid-task
    await startTask(page, "[slow] Compare open-source agent frameworks.");
    await expect(panel.getByText("Running", { exact: true })).toBeVisible({ timeout: 30_000 });
    const tabs = page.getByRole("navigation", { name: "Agent sections" });
    await tabs.getByRole("link", { name: "Overview" }).click();
    await page.waitForURL(new RegExp(`/agents/${id}$`));
    await expect(progress(page)).toHaveCount(0);
    await tabs.getByRole("link", { name: "Test" }).click();
    await expect(progress(page).getByText("Running", { exact: true })).toBeVisible({ timeout: 30_000 });
    await progress(page).getByRole("button", { name: "Simulate a restart" }).click();
    await expect(progress(page).getByText("Finished", { exact: true })).toBeVisible({ timeout: 90_000 });
    await expect(page.getByRole("region", { name: "Report" }).getByRole("link", { name: SOURCE })).toBeVisible();
    await expect(page.getByText("Lost the live view. Refresh to see the latest.")).toHaveCount(0);
    await expectNoA11yViolations(page);

    // 4. Activity lists those tasks, and a task's detail has its timeline and report
    await tabs.getByRole("link", { name: "Activity" }).click();
    await page.waitForURL(new RegExp(`/agents/${id}/activity$`));
    const tasks = page.getByRole("list", { name: "Tasks" });
    await expect(tasks.getByRole("listitem")).toHaveCount(3);
    await expect(tasks.getByText("Cancelled", { exact: true })).toHaveCount(1);
    await expect(tasks.getByText("Finished", { exact: true })).toHaveCount(2);
    await page.getByRole("group", { name: "Filter tasks" }).getByRole("button", { name: "Finished" }).click();
    await expect(tasks.getByRole("listitem")).toHaveCount(2);
    await tasks.getByRole("button").first().click();
    const detail = page.getByRole("dialog", { name: "Task details" });
    const events = detail.getByRole("list", { name: "Timeline" });
    await expect(events).toContainText("Running");
    await expect(events).toContainText("Searched the web");
    await expect(events).toContainText(NOTE);
    await expect(events).toContainText("Finished");
    await expect(detail.getByRole("list", { name: "Plan" }).getByRole("listitem")).toHaveCount(2);
    await expect(detail.getByRole("region", { name: "Report" }).getByRole("link", { name: SOURCE })).toHaveAttribute("href", SOURCE);
    await page.waitForFunction(() => document.getAnimations().every((a) => a.playState !== "running"));
    await expectNoA11yViolations(page);
  },
);
