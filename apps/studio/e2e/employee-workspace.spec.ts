import { test, expect } from "./fixtures";
import type { Page } from "@playwright/test";

// An AI employee's workspace (stubbed API): Work · Role · Learning, and its old tab URLs land on
// their new homes. The names here are neutral test names.
const ID = "prj_e2eemp";
const now = new Date().toISOString();
const PLAN = {
  role: { name: "Inbox helper", goals: ["Keep the inbox short"], instructions: "Summarise new mail." },
  apps: [{ app: "gmail", actions: null }],
  routines: [{ key: "daily", name: "Daily summary", kind: "schedule", cron: "0 8 * * *", timezone: "UTC", instructions: "Summarise." }],
  knowledgeBases: ["Handbook"],
  approvals: "Sending email waits for your OK.",
};
const DRAFT = {
  id: ID,
  prompt: "Keep my inbox short",
  title: "Inbox helper",
  status: "ready",
  messages: [],
  prd: {
    version: 1,
    name: "Inbox helper",
    job: "Keeps the inbox short",
    template: "employee",
    input: "",
    output: "",
    rules: [],
    outOfScope: [],
    tone: "",
    examples: [],
    tools: [],
    employee: PLAN,
    modelTier: { tier: "small", reason: "", modelId: "" },
  },
  build: null,
  createdAt: now,
  updatedAt: now,
};
const EMPLOYEE = { id: "emp_e2e", agent_id: ID, name: "Inbox helper", status: "active", chat_thread_id: "thr_e2e", busy: false };
const ROUTINE = {
  id: "rtn_e2e",
  key: "daily",
  name: "Daily summary",
  kind: "schedule",
  enabled: true,
  next_run_at: null,
  last_run_at: null,
  last_outcome: null,
  last_job_id: null,
  thread_id: "thr_r",
  cron: "0 8 * * *",
  timezone: "UTC",
};
const CHANGES = {
  current: 2,
  currentRules: "- Answer in one line.",
  live: null,
  versions: [
    { number: 2, kind: "improve", summary: "Shorter answers", createdAt: now, planVersion: 1, casesPassed: 0, casesTotal: 0 },
    { number: 1, kind: "plan", summary: "First plan", createdAt: now, planVersion: 1, casesPassed: 0, casesTotal: 0 },
  ],
  changes: [],
};

async function stub(page: Page) {
  // anything not stubbed below is "not found" (the pages show their own empty or error state)
  await page.route(`**/api/projects/${ID}/**`, (r) => r.fulfill({ status: 404, json: { detail: "Not found." } }));
  await page.route(`**/api/projects/${ID}`, (r) => r.fulfill({ json: DRAFT }));
  await page.route(`**/api/projects/${ID}/changes`, (r) => r.fulfill({ json: CHANGES }));
  await page.route("**/api/projects", (r) =>
    r.request().method() === "GET"
      ? r.fulfill({ json: [{ id: ID, title: "Inbox helper", status: "ready", updatedAt: now, messageCount: 1, version: 2, tests_passed: 3, tests_total: 4 }] })
      : r.fallback(),
  );
  await page.route("**/api/employees", (r) => r.fulfill({ json: { employees: [EMPLOYEE] } }));
  await page.route(`**/api/employees/${EMPLOYEE.id}`, (r) => r.fulfill({ json: { ...EMPLOYEE, routines: [ROUTINE], runs: [] } }));
  await page.route("**/api/connections", (r) =>
    r.fulfill({ json: { configured: true, connections: [{ id: "c1", provider: "composio", app: "gmail", label: "work", status: "expired", has_secret: false, created_at: null }] } }),
  );
}

const tabs = (page: Page) => page.getByRole("navigation", { name: "Agent sections" }).getByRole("link");

test("an AI employee has Work, Role and Learning, and its header links to Learning", async ({ page }) => {
  await stub(page);
  await page.goto(`/agents/${ID}/role`);
  await expect(tabs(page)).toHaveText(["Work", "Role", "Learning"]);
  await expect(page.getByRole("link", { name: /3 of 4 saved tests pass/ })).toHaveAttribute("href", `/agents/${ID}/learning`);
  await expect(page.getByRole("link", { name: /Version 2/ })).toHaveAttribute("href", `/agents/${ID}/learning`);
});

test("Role shows its job, routines, apps, rules and knowledge, without Always allowed", async ({ page }) => {
  await stub(page);
  await page.goto(`/agents/${ID}/role`);
  for (const h of ["Its job", "Routines", "App accounts it uses", "Asks you first", "Rules it follows now", "Knowledge it reads"])
    await expect(page.getByRole("heading", { name: h })).toBeVisible();
  await expect(page.getByRole("link", { name: "Change its role" })).toHaveAttribute("href", `/agents/new/${ID}`);
  await expect(page.getByRole("button", { name: "Pause" })).toBeVisible();
  await expect(page.getByRole("switch", { name: "Daily summary" })).toBeChecked();
  await expect(page.getByRole("button", { name: "Run now" })).toBeVisible();
  await expect(page.getByText("Answer in one line.")).toBeVisible();
  await expect(page.getByRole("link", { name: "Needs reconnecting" })).toHaveAttribute("href", "/connections");
  await expect(page.getByText("Always allowed")).toHaveCount(0);
});

test("Learning lists the versions with Go back", async ({ page }) => {
  await stub(page);
  await page.goto(`/agents/${ID}/learning`);
  await expect(page.getByRole("heading", { name: "Versions" })).toBeVisible();
  await expect(page.getByRole("button", { name: "Go back to v1" })).toBeVisible();
  await expect(page.getByRole("button", { name: "Improve" })).toBeVisible();
});

for (const [old, home] of [
  ["/schedule", `/agents/${ID}/role`],
  ["/permissions", `/agents/${ID}/role`],
  ["/changes", `/agents/${ID}/learning`],
  ["/feedback", `/agents/${ID}/learning`],
  ["/settings", "/settings"],
] as const) {
  test(`an AI employee's old ${old} opens ${home}`, async ({ page }) => {
    await stub(page);
    await page.goto(`/agents/${ID}${old}`);
    await expect(page).toHaveURL(new RegExp(`${home.replaceAll("/", "\\/")}$`));
  });
}
