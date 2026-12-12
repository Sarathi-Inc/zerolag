import type { Page } from "@playwright/test";
import { test as base, expect, expectNoA11yViolations } from "./fixtures";

// Delegate's jobs need DBOS, which the first e2e API gives to in-process agents, so this spec's
// browsers carry a cookie that sends /api/* to the second API (playwright.config.ts). The cookie
// is set before the fixture signs up, so the account lives there too.
const test = base.extend({
  context: async ({ context }, run) => {
    await context.addCookies([{ name: "zl-e2e-api", value: "delegate", domain: "localhost", path: "/" }]);
    await run(context);
  },
});

// e2e/mock-anthropic.mjs scripts this task (the "delegate" script) and serves the search results.
const TASK = "Prepare a brief on the e2e topic";
const SEARCHED = "https://example.org/agent-frameworks-2026";
const INVENTED = "A page nobody searched";

const box = (page: Page) => page.getByRole("textbox", { name: "Describe the result you want" });

async function noHorizontalScroll(page: Page) {
  const over = await page.evaluate(() => document.documentElement.scrollWidth > document.documentElement.clientWidth);
  expect(over).toBe(false);
}

/** The system theme (the Studio follows it until a person picks one). */
async function setTheme(page: Page, theme: "light" | "dark") {
  await page.emulateMedia({ colorScheme: theme });
  if (theme === "dark") await expect(page.locator("html")).toHaveClass(/dark/);
  else await expect(page.locator("html")).not.toHaveClass(/dark/);
}

test("the ready page: light and dark, 390px without horizontal scroll", async ({ page }) => {
  await page.setViewportSize({ width: 390, height: 844 });
  await page.goto("/delegate");
  await expect(page.getByRole("heading", { level: 1 })).toContainText("Hand it over.");
  for (const theme of ["light", "dark"] as const) {
    await setTheme(page, theme);
    await expect(box(page)).toBeVisible();
    await noHorizontalScroll(page);
    await expectNoA11yViolations(page);
  }
});

test("a scripted task, start to finish, then a change and a new task", async ({ page }, info) => {
  test.setTimeout(90_000);
  await page.goto("/delegate");
  await box(page).fill(TASK);
  await page.getByRole("button", { name: "Start" }).click();
  await expect(page).toHaveURL(/\/delegate\/ath_[A-Za-z0-9]+$/);
  const url = page.url();
  const threadId = url.split("/").at(-1)!;
  await expect(page.getByRole("heading", { level: 1 })).toHaveText(TASK);

  // the plan ticks to done, with the search in words under its step
  const plan = page.getByRole("region", { name: "Plan" });
  await expect(plan.locator("li[data-state]")).toHaveCount(3);
  await expect(plan.locator('li[data-state="done"]')).toHaveCount(3, { timeout: 45_000 });
  await expect(plan.getByText("Searched the web for “the e2e topic”")).toBeVisible();

  // the result: chip 1 is the page it searched, a link; chip 2 was never seen, so plain text
  const result = page.getByRole("article", { name: "Result" });
  await expect(result).toHaveCount(1);
  await expect(result.getByRole("link", { name: "Source 1" })).toBeVisible();
  await expect(result.getByRole("link", { name: "Source 2" })).toBeVisible();
  const sources = result.getByRole("list", { name: "Sources" }).getByRole("listitem");
  await expect(sources).toHaveCount(2);
  await expect(sources.nth(0).getByRole("link")).toHaveAttribute("href", SEARCHED);
  await expect(sources.nth(1)).toContainText(INVENTED);
  await expect(sources.nth(1).getByRole("link")).toHaveCount(0);
  await expect(page.getByText(/Finished in/)).toBeVisible();
  // the finished task, light and dark (the mobile project is 390px wide)
  for (const theme of ["light", "dark"] as const) {
    await setTheme(page, theme);
    await noHorizontalScroll(page);
    await expectNoA11yViolations(page);
  }

  if (info.project.name !== "mobile") {
    const delegate = page.getByRole("navigation", { name: "Main" }).getByRole("link", { name: /^Delegate/ });
    await expect(delegate).toHaveAttribute("aria-current", "page");
  }

  // a change goes into the same task
  await page.getByRole("textbox", { name: "Message" }).fill("Make it shorter");
  await page.getByRole("button", { name: "Send" }).click();
  await expect(page.getByRole("article", { name: "Result" })).toHaveCount(2, { timeout: 45_000 });
  await expect(page.getByText("Short version: the e2e topic is well covered")).toBeVisible();
  expect(page.url()).toBe(url);
  await expect(page.getByRole("button", { name: "New task" })).toBeVisible();

  // a new task clears the page
  await page.getByRole("button", { name: "New task" }).click();
  await expect(page).toHaveURL(/\/delegate$/);
  await expect(box(page)).toHaveValue("");

  // Home's receipt links back to the task
  await page.goto("/home");
  const receipt = page.getByRole("link", { name: `Delegate finished “${TASK}”.` });
  await expect(receipt.first()).toHaveAttribute("href", `/delegate/${threadId}`);

  // the old address still opens it
  await page.goto(`/assistant/${threadId}`);
  await expect(page).toHaveURL(new RegExp(`/delegate/${threadId}$`));
  await expect(page.getByRole("heading", { level: 1 })).toHaveText(TASK);
});

// The "delegate-asks" script in e2e/mock-anthropic.mjs: Delegate asks which city, then carries on.
const OFFSITE = "Plan the e2e offsite";

test("Delegate asks a question, and the answer carries the task on", async ({ page }) => {
  test.setTimeout(90_000);
  await page.goto("/delegate");
  await box(page).fill(OFFSITE);
  await page.getByRole("button", { name: "Start" }).click();
  await expect(page).toHaveURL(/\/delegate\/ath_[A-Za-z0-9]+$/);
  const url = page.url();
  const threadId = url.split("/").at(-1)!;

  // the question is a card to answer, not a finished task
  const asks = page.getByRole("region", { name: "Delegate asks" });
  await expect(asks).toBeVisible({ timeout: 45_000 });
  await expect(asks).toContainText("Which city?");
  await expect(asks).toContainText("Answer below, and it carries on.");
  await expect(page.getByText("Delegate · needs your answer")).toBeVisible();
  await expect(page.getByRole("status").filter({ hasText: "Needs your answer" })).toBeVisible();
  await expect(page.getByText(/Finished in/)).toHaveCount(0);
  const message = page.getByRole("textbox", { name: "Message" });
  await expect(message).toHaveAttribute("placeholder", "Answer its question…");
  await expect(message).toBeFocused();

  // Home: it waits on the person, and it hasn't finished
  await page.goto("/home");
  const need = page.getByRole("listitem").filter({ hasText: "Delegate has a question for you" });
  await expect(need.getByRole("link", { name: "Open" })).toHaveAttribute("href", `/delegate/${threadId}`);
  await expect(page.getByRole("link", { name: `Delegate finished “${OFFSITE}”.` })).toHaveCount(0);

  // the answer goes into the same task, which plans, works and finishes
  await page.goto(url);
  await page.getByRole("textbox", { name: "Message" }).fill("Lisbon");
  await page.getByRole("button", { name: "Send" }).click();
  const plan = page.getByRole("region", { name: "Plan" });
  await expect(plan.locator('li[data-state="done"]')).toHaveCount(2, { timeout: 45_000 });
  await expect(page.getByText("The e2e offsite is set for Lisbon")).toBeVisible();
  await expect(page.getByText(/Finished in/)).toBeVisible();
  await expect(page.getByText("Delegate · done")).toBeVisible();
  expect(page.url()).toBe(url);

  // Home: finished now, and nothing waits
  await page.goto("/home");
  await expect(page.getByRole("link", { name: `Delegate finished “${OFFSITE}”.` }).first()).toHaveAttribute(
    "href",
    `/delegate/${threadId}`,
  );
  await expect(page.getByText("Delegate has a question for you")).toHaveCount(0);
});

test("History lists past tasks and opens one", async ({ page }) => {
  test.setTimeout(120_000);
  // the two scripted runs: one finishes, one ends asking which city
  await page.goto("/delegate");
  await box(page).fill(TASK);
  await page.getByRole("button", { name: "Start" }).click();
  await expect(page).toHaveURL(/\/delegate\/ath_[A-Za-z0-9]+$/);
  const done = page.url().split("/").at(-1)!;
  await expect(page.getByText(/Finished in/)).toBeVisible({ timeout: 45_000 });
  await page.goto("/delegate");
  await box(page).fill(OFFSITE);
  await page.getByRole("button", { name: "Start" }).click();
  await expect(page).toHaveURL(/\/delegate\/ath_[A-Za-z0-9]+$/);
  await expect(page.getByRole("region", { name: "Delegate asks" })).toBeVisible({ timeout: 45_000 });

  // the task page links to History
  await page.getByRole("link", { name: "History" }).click();
  await expect(page).toHaveURL(/\/delegate\/history$/);
  await expect(page.getByRole("heading", { level: 1 })).toHaveText("History");
  const rows = page.getByRole("main").getByRole("link").filter({ hasText: /e2e/ });
  await expect(rows).toHaveCount(2);
  await expect(page.getByRole("link", { name: new RegExp(OFFSITE) })).toContainText("Needs your answer");
  await expect(page.getByRole("link", { name: new RegExp(TASK) })).toContainText("Done");
  await expect(page.getByRole("heading", { name: "Today" })).toBeVisible();
  await expect(page.getByText("Page 1 of 1")).toBeVisible();
  await expect(page.getByRole("button", { name: "Previous" })).toBeDisabled();
  await expect(page.getByRole("button", { name: "Next" })).toBeDisabled();
  for (const theme of ["light", "dark"] as const) {
    await setTheme(page, theme);
    await noHorizontalScroll(page);
    await expectNoA11yViolations(page);
  }

  // search narrows them, and the search is in the address
  await page.getByRole("searchbox", { name: "Search your tasks" }).fill("BRIEF");
  await expect(page).toHaveURL(/\/delegate\/history\?q=BRIEF$/);
  await expect(rows).toHaveCount(1);
  await expect(rows.first()).toContainText(TASK);
  await page.getByRole("searchbox", { name: "Search your tasks" }).fill("nothing like this");
  await expect(page.getByText("No tasks match “nothing like this”.")).toBeVisible();

  // clicking one opens it, to see it or carry on
  await page.getByRole("searchbox", { name: "Search your tasks" }).fill("brief");
  await expect(rows).toHaveCount(1);
  await rows.first().click();
  await expect(page).toHaveURL(new RegExp(`/delegate/${done}$`));
  await expect(page.getByRole("heading", { level: 1 })).toHaveText(TASK);
  await expect(page.getByRole("textbox", { name: "Message" })).toBeEnabled();
});

test("an OK inside a task: light and dark at 390px", async ({ page }) => {
  // A Delegate OK needs a connected app, which e2e has none of: the task and its approval are
  // stubbed, so this checks only how the light approval card sits inside the deep card.
  const now = new Date().toISOString();
  const thread = {
    id: "ath_okcheck",
    title: "Send the brief",
    private: false,
    spent_usd: "0.01",
    seconds: 4,
    jobs: 1,
    job: { id: "asj_ok", status: "waiting", steps: 1, spent_usd: "0.01", active_seconds: 4, started_at: now, ended_at: null },
    messages: [
      { id: "asm_1", role: "user", kind: "text", body: { text: "Send the brief" }, created_at: now, job_id: null },
      { id: "asm_2", role: "assistant", kind: "approval", body: { approval_id: "apr_ok" }, created_at: now, job_id: "asj_ok" },
    ],
  };
  const approval = {
    id: "apr_ok",
    agent_id: "prj_delegate",
    agent_name: "Delegate",
    summary: "Send the brief to the team",
    status: "pending",
    edited: false,
    item_count: 1,
    risk_counts: { send: 1 },
    created_at: now,
    expires_at: new Date(Date.now() + 86_400_000).toISOString(),
    decided_at: null,
    remembers: true,
    items: [
      {
        id: "api_1",
        position: 0,
        app: "gmail",
        action: "send_email",
        risk: "send",
        label: "Send the brief",
        selected: true,
        edited: false,
        status: "pending",
        error: null,
        args: { to: "team@example.com", subject: "The brief", body: "Here it is." },
      },
    ],
  };
  await page.route("**/api/assistant/threads/ath_okcheck", (r) => r.fulfill({ json: thread }));
  await page.route("**/api/assistant/threads/ath_okcheck/events*", (r) => r.fulfill({ json: { messages: [], job: thread.job } }));
  await page.route("**/api/assistant/jobs/asj_ok/steps", (r) => r.fulfill({ json: { steps: [] } }));
  await page.route("**/api/approvals/apr_ok", (r) => r.fulfill({ json: approval }));

  await page.setViewportSize({ width: 390, height: 844 });
  await page.goto("/delegate/ath_okcheck");
  const ask = page.getByRole("region", { name: "Needs your OK" });
  for (const theme of ["light", "dark"] as const) {
    await setTheme(page, theme);
    await expect(ask.getByText("Send the brief to the team").first()).toBeVisible();
    // the card rises in (an opacity animation): check the colours once it has landed
    await ask.evaluate((el) => Promise.all(el.getAnimations({ subtree: true }).map((a) => a.finished)));
    await noHorizontalScroll(page);
    await expectNoA11yViolations(page);
  }
});

test("⌘K hands the typed words to Delegate", async ({ page }) => {
  await page.goto("/home");
  await expect(page.getByRole("button", { name: "Search or hand over" })).toBeVisible();
  await page.keyboard.press("Control+k");
  const palette = page.getByRole("dialog", { name: "Search or hand over" });
  await palette.getByRole("combobox").fill(TASK);
  await expect(palette.getByRole("option", { selected: true })).toContainText(`Delegate: “${TASK}”`);
  await page.keyboard.press("Enter");
  await expect(page).toHaveURL(/\/delegate\/ath_[A-Za-z0-9]+$/);
  await expect(page.getByRole("heading", { level: 1 })).toHaveText(TASK);
  await expect(page.getByRole("article", { name: "Result" })).toHaveCount(1, { timeout: 45_000 });
});
