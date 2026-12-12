import { test, expect, expectNoA11yViolations } from "./fixtures";
import type { Page } from "@playwright/test";

/** The four Level 1 starter prompts (Global Constraints), in order. */
const TEMPLATES = ["Customer FAQ assistant", "Writing assistant", "Ticket classifier", "Meeting-notes summarizer"];

const now = new Date().toISOString();

/** One Needs-you row of each kind, a busy week and one feed item. Real aggregation is pytest's job. */
const STUB = {
  needs: [
    { kind: "approvals", count: 1, agent_id: null, agent_name: null },
    { kind: "proposal", count: 1, agent_id: "prj_one", agent_name: "Helper One", passed: 5, total: 6 },
    { kind: "connection", count: 1, app: "gmail", label: "work" },
    { kind: "memories", count: 2 },
    { kind: "stopped", count: 1, agent_id: "prj_two", agent_name: "Helper Two" },
  ],
  team: { employees: 2, working: 1, paused: 0, needs_you: 1, deployed: 1 },
  week: { since: now, jobs_done: 7, tests_passed: 5, tests_total: 6, versions_approved: 1, reverts: 0 },
  feed: [{ at: now, kind: "job_done", agent_id: "prj_one", agent_name: "Helper One" }],
};

const ROWS = [
  { title: "1 approval waiting", cta: "Review", href: "/approvals" },
  { title: "Helper One has an improvement ready", cta: "Review", href: "/agents/prj_one/changes" },
  { title: "Gmail needs signing in again", cta: "Open Connections", href: "/integrations" },
  { title: "2 new memories to check", cta: "Open Memory", href: "/memory" },
  { title: "Helper Two stopped", cta: "Open", href: "/agents/prj_two" },
];

async function stubHome(page: Page) {
  await page.route("**/api/home", (route) => route.fulfill({ json: STUB }));
}

const h1 = (page: Page) => page.getByRole("heading", { level: 1 });
const needs = (page: Page) => page.getByRole("list", { name: "Needs you" }).getByRole("listitem");

test("a new account is all caught up", async ({ page }) => {
  await page.goto("/home");
  await expect(h1(page)).toContainText("You're all caught up.");
  await expect(h1(page).locator("em")).toHaveCSS("font-style", "italic");
  await expect(needs(page)).toHaveCount(0);
  await expect(page.getByRole("region", { name: "Your team" }).getByRole("link")).toHaveText("No agents yet.");
  await expect(page.getByRole("region", { name: "Your team" }).getByRole("link")).toHaveAttribute("href", "/agents");
  await expect(
    page.getByRole("region", { name: "Since yesterday" }).getByText("Nothing yet. What your team does shows up here."),
  ).toBeVisible();
  await expect(page.getByRole("link", { name: "Hand something over" })).toHaveAttribute("href", "/assistant");
});

test("every Needs-you row links to where it is handled", async ({ page }) => {
  await stubHome(page);
  await page.goto("/home");
  await expect(h1(page)).toContainText("Five things need you.");
  await expect(h1(page).locator("em")).toHaveText("Five things");
  await expect(h1(page).locator("em")).toHaveCSS("font-style", "italic");
  await expect(needs(page)).toHaveCount(ROWS.length);
  for (const [i, row] of ROWS.entries()) {
    const item = needs(page).nth(i);
    await expect(item).toContainText(row.title);
    await expect(item.getByRole("link", { name: row.cta, exact: true })).toHaveAttribute("href", row.href);
  }
  await expect(page.getByRole("region", { name: "Your team" }).getByRole("link")).toHaveText(
    "2 AI employees · 1 working · 1 needs you · and 1 deployed agent",
  );
  const week = page.getByRole("region", { name: /This week/ });
  await expect(week).toContainText("7");
  await expect(week).toContainText("5 / 6");
  const feed = page.getByRole("region", { name: "Since yesterday" });
  await expect(feed.getByRole("link", { name: "Helper One finished a job." })).toHaveAttribute(
    "href",
    "/agents/prj_one",
  );
});

test("Home that can't load says so and retries", async ({ page }) => {
  let fail = true;
  await page.route("**/api/home", (route) =>
    fail ? route.fulfill({ status: 500, json: { detail: "down" } }) : route.fulfill({ json: STUB }),
  );
  await page.goto("/home");
  await expect(page.getByText("Home couldn't load. Try again.")).toBeVisible();
  fail = false;
  await page.getByRole("button", { name: "Try again" }).click();
  await expect(h1(page)).toContainText("Five things need you.");
});

test("onboarding's prompt still starts an agent", async ({ page }) => {
  await page.goto("/home?prompt=Build%20a%20ticket%20classifier");
  await page.waitForURL(/\/agents\/new\/prj_[^/?]+$/);
  await expect(page.getByRole("log", { name: "Conversation" }).getByText("Build a ticket classifier")).toBeVisible();
});

for (const scheme of ["light", "dark"] as const) {
  test(`home has no serious a11y violations (${scheme})`, async ({ page }) => {
    await page.emulateMedia({ colorScheme: scheme });
    await page.goto("/home");
    await expect(h1(page)).toContainText("You're all caught up.");
    await expectNoA11yViolations(page);
    await stubHome(page);
    await page.reload();
    await expect(needs(page)).toHaveCount(ROWS.length);
    await expectNoA11yViolations(page);
  });
}

// Templates and Agents had their cases here before Home became a briefing; they stay until
// those pages move (Task 6 sends /templates to /agents/new).

test("the Templates page shows the four Level 1 prompts", async ({ page }) => {
  await page.goto("/templates");
  const cards = page.getByRole("main").getByRole("listitem");
  await expect(cards).toHaveCount(4);
  for (const t of TEMPLATES) await expect(cards.filter({ hasText: t })).toHaveCount(1);
  await expect(page.getByRole("heading", { name: "Chat agents" })).toBeVisible();
  await expect(page.getByRole("heading", { name: "Input → output" })).toBeVisible();
  for (const old of ["Research assistant", "Sales automation", "Report scheduler"]) {
    await expect(page.getByText(old)).toHaveCount(0);
  }
});

test("agents list starts empty, with no sample agents", async ({ page }) => {
  await page.goto("/agents");
  await expect(page.getByText("No agents yet — describe one on Home")).toBeVisible();
  await expect(page.getByRole("link", { name: /Customer Support Agent/ })).toHaveCount(0);
  await page.getByRole("main").getByRole("link", { name: "Go to Home" }).click();
  await expect(page).toHaveURL(/\/home$/);
});

test("agents filter and search", async ({ page }) => {
  const draft = await (await page.request.post("/api/projects", { data: { prompt: "Build a writing assistant" } })).json();
  await page.request.post("/api/projects", { data: { prompt: "Build a support agent" } });
  await page.request.post("/api/projects/" + draft.id + "/messages", { data: { text: "Make it more formal" } });
  await page.goto("/agents");
  const rows = page.getByRole("list", { name: "Agents" }).getByRole("link");
  await expect(rows).toHaveCount(2);
  const filters = page.getByRole("radiogroup", { name: "Status" }).getByRole("radio");
  await expect(filters).toHaveCount(5);
  for (const [i, name] of ["All", "Draft", "Building", "Ready", "Needs attention"].entries()) {
    await expect(filters.nth(i)).toHaveAccessibleName(name);
  }
  await page.getByRole("radio", { name: "Ready" }).click();
  await expect(page.getByText("No agents match")).toBeVisible();
  await page.getByRole("radio", { name: "Draft" }).click();
  await expect(rows).toHaveCount(2);
  await page.getByRole("radio", { name: "All" }).click();
  await page.getByRole("searchbox", { name: "Search agents" }).fill("support");
  await expect(rows).toHaveCount(1);
  await expect(rows.first()).toContainText("Build a support agent");
  await page.getByRole("searchbox", { name: "Search agents" }).fill("zzz");
  await expect(page.getByText("No agents match")).toBeVisible();
});

for (const path of ["/templates", "/agents"]) {
  test(`a11y ${path}`, async ({ page }) => {
    await page.goto(path);
    await page.getByRole("heading", { level: 1 }).waitFor();
    await expectNoA11yViolations(page);
  });
}
