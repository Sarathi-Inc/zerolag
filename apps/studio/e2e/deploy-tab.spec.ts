// The Deploy tab against the real deploy API: the API runs deployed agents in-process
// (ZEROLAG_RUNTIME=inprocess, playwright.config.ts) and serves them publicly at
// /agents/<slug>/… on 8100 (ZEROLAG_PUBLIC_BASE_URL), so the endpoints the page shows are
// the ones these tests call. The agent's model calls go to the scripted mock.
import { test, expect, expectNoA11yViolations } from "./fixtures";
import { request as playwrightRequest, type APIRequestContext, type Page } from "@playwright/test";

const SUPPORT_PROMPT = "Build a customer support agent that answers questions about orders and returns.";
const GOOD_ANSWER = "Shipping usually takes 3 to 5 days.";
const API = "http://localhost:8100";

const mark = (flags = "") => `[zl:${Date.now().toString(36)}${Math.random().toString(36).slice(2, 8)}:${flags}]`;

/** A project built through the API (support plan, the mock's flags), waited on until `status`. */
async function builtProject(page: Page, flags = "", status = "ready") {
  const created = await page.request.post("/api/projects", { data: { prompt: `${SUPPORT_PROMPT} ${mark(flags)}` } });
  expect(created.status()).toBe(201);
  const { id } = await created.json();
  expect((await (await page.request.post(`/api/projects/${id}/messages`, { data: { text: "Friendly" } })).json()).status).toBe(
    "prd",
  );
  expect((await page.request.post(`/api/projects/${id}/approve`, { data: {} })).status()).toBe(200);
  await expect
    .poll(async () => (await (await page.request.get(`/api/projects/${id}`)).json()).status, { timeout: 30_000 })
    .toBe(status);
  return id as string;
}

// A caller outside Zerolag: no Zerolag cookies, only the agent's own key.
let outside: APIRequestContext;
test.beforeAll(async () => {
  outside = await playwrightRequest.newContext();
});
test.afterAll(async () => {
  await outside.dispose();
});

async function callRest(url: string, key: string | null) {
  return outside.post(url, {
    headers: key ? { Authorization: `Bearer ${key}` } : {},
    data: { input: "How long does shipping take?" },
  });
}

const deployButton = (page: Page) => page.getByRole("button", { name: /^(Deploy|Deploy again)$/ });
const endpoints = (page: Page) => page.getByRole("region", { name: "Endpoints" });

/** The once-only key dialog: reads the key, then closes it. */
async function takeKey(page: Page) {
  const dialog = page.getByRole("dialog", { name: "Your agent's API key" });
  await expect(dialog).toBeVisible({ timeout: 30_000 });
  await expect(dialog).toContainText("Copy it now — you won't see it again");
  const key = await dialog.getByRole("textbox", { name: "API key" }).inputValue();
  expect(key.length).toBeGreaterThanOrEqual(32);
  await dialog.getByRole("button", { name: "I've saved it" }).click();
  await expect(dialog).toHaveCount(0);
  return key;
}

async function restUrl(page: Page) {
  const url = (await endpoints(page).getByTestId("endpoint-rest").textContent())!.trim();
  expect(url).toMatch(new RegExp(`^${API}/agents/[a-z0-9-]+/v1/runs$`));
  return url;
}

test.describe("the Deploy tab", () => {
  test.setTimeout(120_000);

  test("deploy, key once, endpoints that answer, Live in the list, stop → 404", async ({ page }) => {
    const id = await builtProject(page);
    // hold the deploy a moment so its progress is visible
    await page.route("**/api/projects/*/deploy", async (route) => {
      await new Promise((r) => setTimeout(r, 800));
      await route.fallback();
    });
    // and hold the progress reads, so the key is seen while the agent is still deploying
    let release: () => void = () => {};
    const held = new Promise<void>((r) => (release = r));
    let deployed = false;
    await page.route("**/api/projects/*/deployment", async (route) => {
      if (deployed) await held;
      await route.fallback();
    });
    await page.goto(`/agents/${id}/deploy`);
    await expect(page.getByRole("heading", { name: "Deploy your agent" })).toBeVisible();
    await expect(page.getByText("Arrives in the next update")).toHaveCount(0);

    deployed = true;
    await deployButton(page).click();
    await expect(page.getByRole("status").filter({ hasText: "Deploying your agent" })).toBeVisible();
    // the deploy answers with the key at once: the dialog opens before the agent is live
    await expect(page.getByRole("dialog", { name: "Your agent's API key" })).toBeVisible();
    await expect(page.getByText("Deploying your agent…")).toBeVisible();
    await expect(page.getByRole("heading", { name: "Your agent is live" })).toHaveCount(0);
    const key = await takeKey(page);
    expect(key.startsWith("zla_")).toBe(true);
    release();

    await expect(page.getByRole("heading", { name: "Your agent is live" })).toBeVisible();
    const list = endpoints(page);
    for (const [key, name, suffix] of [
      ["rest", "REST", "/v1/runs"],
      ["mcp", "MCP", "/mcp"],
      ["a2aCard", "A2A card", "/.well-known/agent-card.json"],
      ["a2a", "A2A", "/a2a"],
    ]) {
      await expect(list.getByTestId(`endpoint-${key}`)).toHaveText(new RegExp(`^${API}/agents/[a-z0-9-]+${suffix.replace(/\./g, "\\.")}$`));
      await expect(list.getByRole("button", { name: `Copy the ${name} endpoint` })).toBeVisible();
    }
    const url = await restUrl(page);

    // the key is gone from the page once the dialog closes; only its mask stays
    expect(await page.content()).not.toContain(key);
    await expect(page.getByText("Hidden — shown once")).toBeVisible();
    await expect(endpoints(page).getByText("zla_••••••••")).toBeVisible();
    await expect(page.getByRole("button", { name: "Rotate key" })).toBeVisible();

    // the snippets name the key by its env var, never the key itself
    const snippets = page.getByRole("region", { name: "Call your agent" });
    await expect(snippets.locator("pre")).toContainText(`curl -X POST ${url}`);
    await snippets.getByRole("tab", { name: "MCP" }).click();
    await expect(snippets.locator("pre")).toContainText('"mcpServers"');
    await expect(snippets).toContainText("Accept: application/json, text/event-stream");
    await snippets.getByRole("tab", { name: "A2A" }).click();
    await expect(snippets.locator("pre").first()).toContainText(".well-known/agent-card.json");
    await expect(snippets.locator("pre").nth(1)).toContainText('"method":"message/send"');
    await expect(snippets.locator("pre").nth(1)).toContainText("Authorization: Bearer $AGENT_API_KEY");

    // a caller outside Zerolag reaches the agent with its key
    const ok = await callRest(url, key);
    expect(ok.status()).toBe(200);
    expect((await ok.json()).output).toContain(GOOD_ANSWER);
    expect((await callRest(url, null)).status()).toBe(401);

    // a reload shows the deployment, never the key again
    await page.reload();
    await expect(page.getByRole("heading", { name: "Your agent is live" })).toBeVisible();
    await expect(page.getByRole("dialog")).toHaveCount(0);
    expect(await page.content()).not.toContain(key);

    // the package downloads as a zip
    const download = page.getByRole("link", { name: "Download package" });
    await expect(download).toHaveAttribute("href", `/api/projects/${id}/package.zip`);
    const zip = await page.request.get(`/api/projects/${id}/package.zip`);
    expect(zip.status()).toBe(200);
    expect(zip.headers()["content-type"]).toBe("application/zip");

    // running in the Agents list: reached as an API, an MCP server and an A2A agent
    await page.goto("/agents");
    const row = page.getByRole("list", { name: "Agents you've deployed" }).locator(`a[href="/agents/${id}"]`);
    for (const how of ["API", "MCP", "A2A"]) await expect(row).toContainText(how);
    await expect(row).not.toContainText("Not deployed");

    await page.goto(`/agents/${id}/deploy`);
    await page.getByRole("button", { name: "Stop" }).click();
    const confirm = page.getByRole("alertdialog", { name: "Stop this agent?" });
    await confirm.getByRole("button", { name: "Stop agent" }).click();
    await expect(page.getByRole("heading", { name: "Your agent is stopped" })).toBeVisible();
    await expect(deployButton(page)).toHaveText("Deploy again");

    const gone = await callRest(url, key);
    expect(gone.status()).toBe(404);
    expect((await gone.json()).detail).toBe("No agent is deployed at this address.");
  });

  test("redeploy keeps the key; rotate makes a new one and the old one stops working", async ({ page }) => {
    const id = await builtProject(page);
    await page.goto(`/agents/${id}/deploy`);
    await deployButton(page).click();
    const first = await takeKey(page);
    const url = await restUrl(page);

    await page.getByRole("button", { name: "Redeploy" }).click();
    await page.getByRole("alertdialog", { name: "Redeploy this agent?" }).getByRole("button", { name: "Redeploy" }).click();
    await expect(page.getByText("Redeployed — the key is unchanged")).toBeVisible({ timeout: 30_000 });
    await expect(page.getByRole("dialog", { name: "Your agent's API key" })).toHaveCount(0);
    expect((await callRest(url, first)).status()).toBe(200);

    await page.getByRole("button", { name: "Rotate key" }).click();
    await page.getByRole("alertdialog", { name: "Rotate the API key?" }).getByRole("button", { name: "Rotate key" }).click();
    await expect(page.getByRole("dialog", { name: "Your agent's API key" })).toBeVisible({ timeout: 30_000 });
    await expect(page.getByRole("alertdialog")).toHaveCount(0); // the confirm closed before the key showed
    const second = await takeKey(page);
    await expect(page.getByRole("heading", { name: "Your agent is live" })).toBeVisible();
    await expect(page.getByRole("status").filter({ hasText: "Making a new key" })).toHaveCount(0, { timeout: 30_000 });
    expect(second).not.toBe(first);
    expect((await callRest(url, first)).status()).toBe(401);
    expect((await callRest(url, second)).status()).toBe(200);
    await expect(endpoints(page).getByTestId("endpoint-rest")).toHaveText(url); // the address stays
  });

  // Tagged @long-running: runs in its own one-worker project (playwright.config.ts), since the
  // in-process runtime runs one task agent at a time (DBOS is one per process).
  test("a long-running agent: webhook secret once, curl snippets that work, rotation", { tag: "@long-running" }, async ({
    page,
  }) => {
    test.setTimeout(240_000);
    const created = await page.request.post("/api/projects", {
      data: {
        prompt: `Build a long-running agent that researches open-source AI agent frameworks and writes a report with sources. ${mark()}`,
      },
    });
    expect(created.status()).toBe(201);
    const { id } = await created.json();
    await expect
      .poll(async () => (await (await page.request.get(`/api/projects/${id}`)).json()).status, { timeout: 60_000 })
      .toBe("prd");
    expect((await page.request.post(`/api/projects/${id}/approve`, { data: {} })).status()).toBe(200);
    await expect
      .poll(async () => (await (await page.request.get(`/api/projects/${id}`)).json()).status, { timeout: 150_000 })
      .toBe("ready");

    try {
      await page.goto(`/agents/${id}/deploy`);
      await deployButton(page).click();
      // the first deploy shows the key and the webhook secret together, once
      const dialog = page.getByRole("dialog", { name: "Your agent's API key" });
      await expect(dialog).toBeVisible({ timeout: 60_000 });
      const key = await dialog.getByRole("textbox", { name: "API key" }).inputValue();
      const secret1 = await dialog.getByRole("textbox", { name: "Webhook secret" }).inputValue();
      expect(secret1).toMatch(/^whsec_/);
      await dialog.getByRole("button", { name: "I've saved them" }).click();
      await expect(page.getByRole("heading", { name: "Your agent is live" })).toBeVisible({ timeout: 60_000 });
      expect(await page.content()).not.toContain(secret1);

      // the snippets: the start one works against the public URL
      const calls = page.getByRole("region", { name: "Call your agent" });
      const start = calls.locator("pre").first();
      await expect(start).toContainText("/v1/tasks");
      const text = (await start.textContent())!;
      const url = text.match(/curl -X POST (\S+)/)![1];
      expect(url.startsWith(API)).toBe(true);
      const started = await outside.post(url, {
        headers: { Authorization: `Bearer ${key}` },
        data: { input: "Which open-source agent frameworks came out recently?" },
      });
      expect(started.status()).toBe(202);
      const task = await started.json();
      const polled = await outside.get(`${url}/${task.id}`, { headers: { Authorization: `Bearer ${key}` } });
      expect(polled.status()).toBe(200);
      await calls.getByRole("tab", { name: "Webhooks" }).click();
      await expect(calls).toContainText("raw + \"=\" * (-len(raw) % 4)");
      await calls.getByRole("tab", { name: "MCP" }).click();
      await expect(calls).toContainText("start_task");

      // a reload: the secret is gone, only its mask stays
      await page.reload();
      await expect(page.getByRole("heading", { name: "Your agent is live" })).toBeVisible();
      await expect(page.getByRole("dialog")).toHaveCount(0);
      expect(await page.content()).not.toContain(secret1);
      await expect(page.getByText("whsec_••••••••")).toBeVisible();

      // rotate: confirm first, then a new secret shows once
      await page.getByRole("button", { name: "Rotate webhook secret" }).click();
      await page
        .getByRole("alertdialog", { name: "Rotate the webhook secret?" })
        .getByRole("button", { name: "Rotate secret" })
        .click();
      const rotated = page.getByRole("dialog", { name: "Your agent's webhook secret" });
      await expect(rotated).toBeVisible({ timeout: 60_000 });
      const secret2 = await rotated.getByRole("textbox", { name: "Webhook secret" }).inputValue();
      expect(secret2).toMatch(/^whsec_/);
      expect(secret2).not.toBe(secret1);
      await rotated.getByRole("button", { name: "I've saved it" }).click();
      // The note is only for the restart; once the agent runs again it goes away.
      await expect(page.getByText("The agent restarts with the new secret. Check its status above.")).toBeHidden({
        timeout: 60_000,
      });
      expect(await page.content()).not.toContain(secret2);
      await page.reload();
      expect(await page.content()).not.toContain(secret2);
    } finally {
      // stop the deployment, so its task agent doesn't outlive the test
      await page.request.post(`/api/projects/${id}/undeploy`, { data: {} });
    }
  });

  test("an agent that isn't ready can't be deployed yet", async ({ page }) => {
    const id = await builtProject(page, "fail-once", "build_failed");
    await page.goto(`/agents/${id}/deploy`);
    await expect(page.getByRole("heading", { name: "Your agent isn't ready to deploy yet" })).toBeVisible();
    await expect(deployButton(page)).toHaveCount(0);
    await expect(page.getByRole("link", { name: "See the build" })).toHaveAttribute("href", `/agents/new/${id}`);
  });

  for (const theme of ["light", "dark"] as const) {
    test(`not deployed and live both pass axe (${theme})`, async ({ page }) => {
      await page.addInitScript((t) => localStorage.setItem("zl-theme", t), theme);
      const id = await builtProject(page);
      await page.goto(`/agents/${id}/deploy`);
      await expect(deployButton(page)).toBeVisible();
      await expectNoA11yViolations(page);
      await deployButton(page).click();
      const dialog = page.getByRole("dialog", { name: "Your agent's API key" });
      await expect(dialog).toBeVisible({ timeout: 30_000 });
      // the dialog fades in: judge its colours once it has settled
      await page.waitForFunction(() => document.getAnimations().every((a) => a.playState !== "running"));
      await expectNoA11yViolations(page);
      await takeKey(page);
      await expect(endpoints(page)).toBeVisible();
      const overflow = await page.evaluate(() => document.scrollingElement!.scrollWidth - document.scrollingElement!.clientWidth);
      expect(overflow, "no horizontal scroll").toBeLessThanOrEqual(0);
      await expectNoA11yViolations(page);
    });
  }
});
