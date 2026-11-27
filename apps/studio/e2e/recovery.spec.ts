// How the creation flow recovers: reloads mid-turn, a description queued from
// Home, failed sends while the person keeps typing, and API errors on Home.
import { test, expect } from "./fixtures";
import type { Page } from "@playwright/test";

const conversation = (page: Page) => page.getByRole("log", { name: "Conversation" });
const chatBox = (page: Page) => page.getByRole("textbox", { name: /Message Zerolag Agent Studio|What should change/ });
const sendButton = (page: Page) => page.getByRole("button", { name: "Send", exact: true });
const thinking = (page: Page) => page.getByRole("status").filter({ hasText: "Thinking…" });
const PENDING = "And it should mention the 30-day window.";

/** A project with one finished turn; its GET is then faked to look like a turn still running. */
async function projectMidTurn(page: Page) {
  const created = await page.request.post("/api/projects", { data: { prompt: "Build a writing assistant" } });
  expect(created.status()).toBe(201);
  const draft = await created.json();
  const pending = { ...draft, messages: [...draft.messages, { id: "m-pending", role: "user", text: PENDING }] };
  return { id: draft.id as string, pending };
}

test("a reload mid-turn shows Thinking… and a busy composer, then the reply", async ({ page }) => {
  const { id, pending } = await projectMidTurn(page);
  const url = `**/api/projects/${id}`;
  await page.route(url, (route) => route.fulfill({ json: pending }));
  await page.goto(`/agents/new/${id}`);
  await expect(conversation(page).getByText(PENDING)).toBeVisible();
  await expect(thinking(page)).toBeVisible();
  await chatBox(page).fill("one more");
  await expect(sendButton(page)).toBeDisabled();

  await page.reload();
  await expect(thinking(page)).toBeVisible();
  await chatBox(page).fill("one more");
  await expect(sendButton(page)).toBeDisabled();

  // the server's reply lands: polling picks up the real project
  await page.unroute(url);
  await expect(thinking(page)).toHaveCount(0);
  await expect(conversation(page).getByText(PENDING)).toHaveCount(0);
  await expect(conversation(page).getByText("Mock reply.")).toBeVisible();
  await expect(sendButton(page)).toBeEnabled();
});

test("polling stops on a 404 and shows the not-found page", async ({ page }) => {
  const { id, pending } = await projectMidTurn(page);
  let gone = false;
  let polls = 0;
  await page.route(`**/api/projects/${id}`, (route) => {
    if (!gone) return route.fulfill({ json: pending });
    polls += 1;
    return route.fulfill({ status: 404, json: { detail: "Not found" } });
  });
  await page.goto(`/agents/new/${id}`);
  await expect(thinking(page)).toBeVisible();
  gone = true;
  await expect(page.getByRole("heading", { name: "We couldn't find that page" })).toBeVisible();
  await page.waitForTimeout(2000);
  expect(polls, "no more polling after the 404").toBe(1);
});

test("polling stops on an API error and offers Retry", async ({ page }) => {
  const { id, pending } = await projectMidTurn(page);
  let down = false;
  let polls = 0;
  await page.route(`**/api/projects/${id}`, (route) => {
    if (!down) return route.fulfill({ json: pending });
    polls += 1;
    return route.fulfill({ status: 500, json: { detail: "Zerolag hit a problem." } });
  });
  await page.goto(`/agents/new/${id}`);
  await expect(thinking(page)).toBeVisible();
  down = true;
  await expect(page.getByRole("heading", { name: "Can't reach Zerolag right now" })).toBeVisible();
  await page.waitForTimeout(2000);
  expect(polls, "no more polling after the error").toBe(1);
  await page.unroute(`**/api/projects/${id}`);
  await page.getByRole("button", { name: "Retry" }).click();
  await expect(conversation(page).getByText("Mock reply.")).toBeVisible();
});

test("after the polling limit a calm line says it's still working", async ({ page }) => {
  const { id, pending } = await projectMidTurn(page);
  await page.clock.install();
  await page.route(`**/api/projects/${id}`, (route) => route.fulfill({ json: pending }));
  await page.goto(`/agents/new/${id}`);
  await expect(thinking(page)).toBeVisible();
  await page.clock.fastForward("02:05");
  await expect(page.getByRole("status").filter({ hasText: "Still working — refresh in a moment." })).toBeVisible();
  await expect(thinking(page)).toHaveCount(0);
});

test("a description queued on Home is still sent after a reload in the same tab", async ({ page }) => {
  // hold the conversation page's first load, so the reload happens before the description is sent
  let held = true;
  await page.route(/\/api\/projects\/prj_[^/]+$/, async (route) => {
    if (held) return route.fulfill({ status: 500, json: { detail: "Unavailable" } });
    return route.continue();
  });
  await page.goto("/home");
  const home = page.getByPlaceholder("What would you like to build?");
  await home.fill("Build a ticket classifier for our inbox");
  await home.press("Enter");
  await page.waitForURL(/\/agents\/new\/[\w-]+$/);
  await expect(page.getByRole("heading", { name: "Can't reach Zerolag right now" })).toBeVisible();
  held = false;
  await page.reload();
  await expect(conversation(page).getByText("Build a ticket classifier for our inbox")).toBeVisible();
  await expect(conversation(page).getByText("Mock reply.")).toBeVisible();
  // sent once: another reload doesn't send it again
  await page.reload();
  await expect(conversation(page).locator('[data-testid="message"][data-role="user"]')).toHaveCount(1);
});

test("text typed during a failed turn is kept; the failed message is offered to copy", async ({ page }) => {
  await page.goto("/agents/new");
  await page.waitForURL(/\/agents\/new\/[\w-]+$/);
  let release!: () => void;
  const held = new Promise<void>((r) => (release = r));
  await page.route("**/api/projects/*/messages", async (route) => {
    await held;
    await route.fulfill({ status: 500, json: { detail: "Zerolag hit a problem. Try again." } });
  });
  await chatBox(page).fill("Build a support agent");
  await chatBox(page).press("Enter");
  await expect(thinking(page)).toBeVisible();
  await chatBox(page).fill("Actually, a refund helper");
  release();
  await expect(page.getByText("Zerolag hit a problem. Try again.")).toBeVisible();
  const toast = page.locator("[data-sonner-toast]").filter({ hasText: "Your last message wasn't sent" });
  await expect(toast).toBeVisible();
  await expect(toast).toContainText("Build a support agent");
  await expect(toast.getByRole("button", { name: "Copy" })).toBeVisible();
  await expect(chatBox(page)).toHaveValue("Actually, a refund helper");
  await expect(sendButton(page)).toBeEnabled();
});

test("a Home submit error toasts the API's detail and keeps the text", async ({ page }) => {
  await page.route("**/api/projects", (route) =>
    route.request().method() === "POST"
      ? route.fulfill({ status: 500, json: { detail: "Zerolag is restarting. Try again in a minute." } })
      : route.continue(),
  );
  await page.goto("/home");
  const home = page.getByPlaceholder("What would you like to build?");
  await home.fill("Build a writing assistant");
  await home.press("Enter");
  await expect(page.getByText("Zerolag is restarting. Try again in a minute.")).toBeVisible();
  await expect(page.getByText("Couldn't start that — try again")).toHaveCount(0);
  await expect(home).toHaveValue("Build a writing assistant");
  await expect(page).toHaveURL(/\/home$/);
});

test("projects with no messages are not listed as agents", async ({ page }) => {
  await page.request.post("/api/projects", { data: {} });
  await page.request.post("/api/projects", { data: { prompt: "Build a ticket classifier" } });
  await page.request.post("/api/projects", { data: {} });
  await page.goto("/agents");
  const rows = page.getByRole("list", { name: "Agents" }).getByRole("link");
  await expect(rows).toHaveCount(1);
  await expect(rows.first()).toContainText("Build a ticket classifier");
  await page.goto("/home");
  const recent = page.getByRole("list", { name: "Recent agents" }).getByRole("link");
  await expect(recent).toHaveCount(1);
  await expect(recent.first()).not.toContainText("New agent");
});

test("with only empty projects, Agents shows its empty state", async ({ page }) => {
  await page.request.post("/api/projects", { data: {} });
  await page.goto("/agents");
  await expect(page.getByText("No agents yet — describe one on Home")).toBeVisible();
});
