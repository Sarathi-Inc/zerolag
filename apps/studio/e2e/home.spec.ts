import { test, expect, expectNoA11yViolations } from "./fixtures";
import type { Page } from "@playwright/test";

/** The four Level 1 starter prompts (Global Constraints), in order. */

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
  week: { since: now, since_date: now.slice(0, 10), jobs_done: 7, tests_passed: 5, tests_total: 6, versions_approved: 1, reverts: 0 },
  feed: [{ at: now, kind: "job_done", agent_id: "prj_one", agent_name: "Helper One" }],
};

const ROWS = [
  { title: "1 approval waiting", cta: "Review", href: "/approvals" },
  { title: "Helper One has an improvement ready", cta: "Review", href: "/agents/prj_one/learning" },
  { title: "Gmail needs signing in again", cta: "Open Connections", href: "/connections" },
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
  // the global h1/h2 em: serif, in --primary
  const primary = await page.evaluate(() => {
    const probe = document.createElement("span");
    probe.style.color = "var(--primary)";
    document.body.append(probe);
    const color = getComputedStyle(probe).color;
    probe.remove();
    return color;
  });
  await expect(h1(page).locator("em")).toHaveCSS("color", primary);
  await expect(h1(page).locator("em")).toHaveCSS("font-family", /serif/i);
  await expect(needs(page)).toHaveCount(0);
  await expect(page.getByRole("region", { name: "Your team" }).getByRole("link")).toHaveText("No AI employees or deployed agents yet.");
  await expect(page.getByRole("region", { name: "Your team" }).getByRole("link")).toHaveAttribute("href", "/agents");
  await expect(
    page
      .getByRole("region", { name: "Recent activity" })
      .getByText("Nothing in the last 7 days. What your team does shows up here."),
  ).toBeVisible();
  await expect(page.getByRole("link", { name: "Hand something over" })).toHaveAttribute("href", "/delegate");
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
  const feed = page.getByRole("region", { name: "Recent activity" });
  await expect(feed.getByRole("link", { name: "Helper One finished a job." })).toHaveAttribute(
    "href",
    "/agents/prj_one",
  );
});

test("the team line counts AI employees with results not opened yet, until their workspace opens", async ({ page }) => {
  await stubHome(page);
  const employee = (id: string, last: string | null) => ({
    id: `emp_${id}`,
    agent_id: `prj_${id}`,
    name: `Helper ${id}`,
    status: "active",
    chat_thread_id: null,
    busy: false,
    last_result_at: last,
  });
  await page.route("**/api/employees", (route) =>
    route.fulfill({ json: { employees: [employee("one", now), employee("two", now), employee("three", null)] } }),
  );
  await page.goto("/home");
  const team = page.getByRole("region", { name: "Your team" }).getByRole("link");
  await expect(team).toHaveText("2 AI employees · 1 working · 1 needs you · 2 with new results · and 1 deployed agent");
  // opening one's workspace marks it seen (kept in this browser)
  await page.evaluate(() =>
    window.localStorage.setItem("zl-agent-opened", JSON.stringify({ prj_one: new Date(Date.now() + 60_000).toISOString() })),
  );
  await page.reload();
  await expect(team).toHaveText("2 AI employees · 1 working · 1 needs you · 1 with new results · and 1 deployed agent");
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

test("Home ignores ?prompt: onboarding no longer hands one over, and nothing starts", async ({ page }) => {
  await page.goto("/home?prompt=Build%20a%20ticket%20classifier");
  await expect(h1(page)).toBeVisible();
  await expect(page).toHaveURL(/\/home\?prompt=/);
  expect(await (await page.request.get("/api/projects")).json()).toHaveLength(0);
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

// The Agents list had its cases here before Home became a briefing.

test("agents list starts empty, with no sample agents", async ({ page }) => {
  await page.goto("/agents");
  await expect(page.getByText("No AI employees yet", { exact: true })).toBeVisible();
  await expect(page.getByRole("link", { name: /Customer Support Agent/ })).toHaveCount(0);
  // the header has a New AI employee link too; the empty state's is the last
  await page.getByRole("main").getByRole("link", { name: "New AI employee" }).last().click();
  await expect(page).toHaveURL(/\/agents\/new(\/prj_[\w-]+)?$/);
});

test("agents filter and search", async ({ page }) => {
  const draft = await (await page.request.post("/api/projects", { data: { prompt: "Build a writing assistant" } })).json();
  await page.request.post("/api/projects", { data: { prompt: "Build a support agent" } });
  await page.request.post("/api/projects/" + draft.id + "/messages", { data: { text: "Make it more formal" } });
  await page.goto("/agents");
  // drafts are listed quietly, In progress
  const rows = page.getByRole("list", { name: "In progress" }).getByRole("link");
  await expect(rows).toHaveCount(2);
  await expect(page.getByRole("heading", { name: "Your AI employees" })).toHaveCount(0);
  await expect(page.getByRole("heading", { name: "Agents you've deployed" })).toHaveCount(0);
  const filters = page.getByRole("radiogroup", { name: "Filter agents" }).getByRole("radio");
  await expect(filters).toHaveCount(5);
  for (const [i, name] of ["All", "Needs you", "Working", "Teams", "Drafts"].entries()) {
    await expect(filters.nth(i)).toHaveAccessibleName(name);
  }
  await page.getByRole("radio", { name: "Needs you" }).click();
  await expect(page.getByText("Nothing matches")).toBeVisible();
  await page.getByRole("radio", { name: "Drafts" }).click();
  await expect(rows).toHaveCount(2);
  await page.getByRole("radio", { name: "All" }).click();
  // search reads names and jobs: the planned draft's job mentions a "support team"
  await page.getByRole("searchbox", { name: "Search AI employees and agents" }).fill("support");
  await expect(rows).toHaveCount(2);
  await page.getByRole("searchbox", { name: "Search AI employees and agents" }).fill("support agent");
  await expect(rows).toHaveCount(1);
  await expect(rows.first()).toContainText("Build a support agent");
  await page.getByRole("searchbox", { name: "Search AI employees and agents" }).fill("zzz");
  await expect(page.getByText("Nothing matches")).toBeVisible();
});

test("a11y /agents", async ({ page }) => {
  await page.goto("/agents");
  await page.getByRole("heading", { level: 1 }).waitFor();
  await expectNoA11yViolations(page);
});
