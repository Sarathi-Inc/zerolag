// How the creation flow recovers: reloads mid-turn, a description queued from
// Home, failed sends while the person keeps typing, and API errors on Home.
import { test, expect, emptyConversation } from "./fixtures";
import type { APIResponse, Page } from "@playwright/test";

const conversation = (page: Page) => page.getByRole("log", { name: "Conversation" });
const chatBox = (page: Page) => page.getByRole("textbox", { name: /Message Zerolag|What should change/ });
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
  // two failed polls in a row are retried; the third ends polling
  expect(polls, "no more polling after three errors in a row").toBe(3);
  await page.unroute(`**/api/projects/${id}`);
  await page.getByRole("button", { name: "Retry" }).click();
  await expect(conversation(page).getByText("Mock reply.")).toBeVisible();
});

test("one failed poll is retried, not shown as an error", async ({ page }) => {
  const { id, pending } = await projectMidTurn(page);
  let down = false;
  let failed = 0;
  await page.route(`**/api/projects/${id}`, (route) => {
    if (down && failed === 0) {
      failed += 1;
      return route.fulfill({ status: 500, json: { detail: "Zerolag hit a problem." } });
    }
    return failed ? route.continue() : route.fulfill({ json: pending });
  });
  await page.goto(`/agents/new/${id}`);
  await expect(thinking(page)).toBeVisible();
  down = true;
  // the real project (no pending message) lands after the one failed poll
  await expect(conversation(page).getByText(PENDING)).toHaveCount(0);
  await expect(thinking(page)).toHaveCount(0);
  expect(failed).toBe(1);
  await expect(page.getByRole("heading", { name: "Can't reach Zerolag right now" })).toHaveCount(0);
});

test("a send cut off by the proxy (502) after reaching the server shows Thinking…, then the reply", async ({
  page,
}) => {
  const MESSAGE = "Build a writing assistant";
  const id = await emptyConversation(page);
  // the page has read the real project before its GET is faked below
  await expect(chatBox(page)).toBeEditable();
  const before = await (await page.request.get(`/api/projects/${id}`)).json();
  let served: Promise<APIResponse> | null = null;
  let cutOff = false;
  let refetched = 0;
  let released = false;
  await page.route("**/api/projects/*/messages", async (route) => {
    // the real request reaches the server and its turn runs on; the browser gets a 502
    served = route.fetch();
    cutOff = true;
    await route.fulfill({ status: 502, contentType: "text/plain", body: "Bad Gateway" });
  });
  // until released, the project reads as the server has it mid-turn: the message stored, no reply yet
  await page.route(`**/api/projects/${id}`, (route) => {
    if (released) return route.continue();
    if (cutOff) refetched += 1;
    return route.fulfill({
      json: { ...before, prompt: MESSAGE, title: MESSAGE, messages: [{ id: "m-1", role: "user", text: MESSAGE }] },
    });
  });
  await chatBox(page).fill(MESSAGE);
  await chatBox(page).press("Enter");
  await expect.poll(() => refetched).toBeGreaterThan(0);
  await expect(thinking(page)).toBeVisible();
  await expect(conversation(page).getByText(MESSAGE)).toBeVisible();
  await expect(page.locator("[data-sonner-toast]")).toHaveCount(0);
  await expect(chatBox(page)).toHaveValue("");

  const real = await served!;
  expect(real.status(), "the real request reached the server").toBe(200);
  released = true;
  await expect(conversation(page).getByText("Mock reply.")).toBeVisible();
  await expect(thinking(page)).toHaveCount(0);
  await expect(conversation(page).locator('[data-testid="message"][data-role="user"]')).toHaveCount(1);
  await expect(page.locator("[data-sonner-toast]")).toHaveCount(0);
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

test("a description queued from New agent is still sent after a reload in the same tab", async ({ page }) => {
  // hold the conversation page's first load, so the reload happens before the description is sent
  let held = true;
  await page.route(/\/api\/projects\/prj_[^/]+$/, async (route) => {
    if (held) return route.fulfill({ status: 500, json: { detail: "Unavailable" } });
    return route.continue();
  });
  // New agent queues the description, then opens the conversation that sends it
  await page.goto("/agents/new?prompt=" + encodeURIComponent("Build a ticket classifier for our inbox"));
  await page.getByRole("textbox", { name: "Describe the work" }).press("Enter");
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
  await emptyConversation(page);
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

test("a failed New agent start toasts the API's detail and stays on New agent", async ({ page }) => {
  await page.route("**/api/projects", (route) =>
    route.request().method() === "POST"
      ? route.fulfill({ status: 500, json: { detail: "Zerolag is restarting. Try again in a minute." } })
      : route.continue(),
  );
  await page.goto("/agents/new?prompt=" + encodeURIComponent("Build a writing assistant"));
  const box = page.getByRole("textbox", { name: "Describe the work" });
  await box.press("Enter");
  await expect(page.getByText("Zerolag is restarting. Try again in a minute.")).toBeVisible();
  await expect(page.getByText("Couldn't start a new agent — try again")).toHaveCount(0);
  // the page and the words stay, ready to try again
  await expect(page.getByRole("heading", { level: 1, name: "New agent" })).toBeVisible();
  await expect(box).toHaveValue("Build a writing assistant");
  await expect(page).toHaveURL(/\/agents\/new\?prompt=/);
});

test("projects with no messages are not listed as agents", async ({ page }) => {
  await page.request.post("/api/projects", { data: {} });
  await page.request.post("/api/projects", { data: { prompt: "Build a ticket classifier" } });
  await page.request.post("/api/projects", { data: {} });
  await page.goto("/agents");
  const rows = page.getByRole("list", { name: "In progress" }).getByRole("link");
  await expect(rows).toHaveCount(1);
  await expect(rows.first()).toContainText("Build a ticket classifier");
  await expect(rows.first()).not.toContainText("New agent");
  // the palette's agent list hides them too
  await page.goto("/home");
  await expect(page.getByRole("heading", { level: 1 })).toBeVisible();
  await page.keyboard.press("Control+k");
  const dialog = page.getByRole("dialog", { name: "Search or hand over" });
  await dialog.getByRole("combobox").fill("ticket classifier");
  await expect(dialog.getByRole("option", { name: /Build a ticket classifier/ })).toHaveCount(1);
  await dialog.getByRole("combobox").fill("New agent");
  await expect(dialog.getByRole("option", { name: /^New agent$/ })).toHaveCount(0);
});

test("with only empty projects, AI employees shows its empty state", async ({ page }) => {
  await page.request.post("/api/projects", { data: {} });
  await page.goto("/agents");
  await expect(page.getByRole("heading", { name: "No AI employees yet" })).toBeVisible();
  await expect(page.getByRole("main").getByRole("link", { name: "New AI employee" }).last()).toHaveAttribute("href", "/agents/new");
});
