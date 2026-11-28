// Settings → Model tokens against the real token API and gateway (which forwards to the mock).
import { test, expect, expectNoA11yViolations } from "./fixtures";
import { request as playwrightRequest, type APIRequestContext, type Page } from "@playwright/test";
import { API } from "./projects";

let outside: APIRequestContext;
test.beforeAll(async () => {
  outside = await playwrightRequest.newContext();
});
test.afterAll(async () => {
  await outside.dispose();
});

const callGateway = (token: string) =>
  outside.post(`${API}/gateway/v1/messages`, {
    headers: { "x-api-key": token, "anthropic-version": "2023-06-01" },
    data: { model: "claude-haiku-5-5", max_tokens: 32, messages: [{ role: "user", content: "Hello" }] },
  });

const tokens = (page: Page) => page.getByRole("region", { name: "Model tokens" });

async function create(page: Page, name: string) {
  await tokens(page).getByRole("button", { name: "Create token" }).click();
  const dialog = page.getByRole("dialog", { name: "Create a model token" });
  await dialog.getByLabel("Token name").fill(name);
  await dialog.getByRole("button", { name: "Create token" }).click();
  const shown = page.getByRole("dialog", { name: "Copy your token" });
  await expect(shown).toContainText(/you won't see it again/i);
  const plaintext = (await shown.getByRole("textbox", { name: "Model token" }).inputValue()).trim();
  expect(plaintext).toMatch(/^zlm_/);
  return { shown, plaintext };
}

test("create a token: shown once, listed, works on the gateway; revoke → gone and 401", async ({ page }) => {
  await page.goto("/settings");
  await expect(tokens(page).getByRole("heading", { name: "No model tokens yet" })).toBeVisible();
  const { shown, plaintext } = await create(page, "laptop");
  await expect(shown.getByRole("button", { name: "Copy token" })).toBeVisible();
  await shown.getByRole("button", { name: "Done" }).click();
  await expect(page.getByRole("dialog")).toHaveCount(0);
  await expect(page.getByRole("textbox", { name: "Model token" })).toHaveCount(0);

  const row = tokens(page).getByRole("row").filter({ hasText: "laptop" });
  await expect(row).toBeVisible();
  await expect(row).toContainText(`${plaintext.slice(0, 12)}…`);
  expect(await page.content()).not.toContain(plaintext);
  await page.reload();
  await expect(row).toBeVisible();
  expect(await page.content()).not.toContain(plaintext);

  // it works against the gateway, and the snippet shows how
  const ok = await callGateway(plaintext);
  expect(ok.status()).toBe(200);
  expect((await ok.json()).content[0].text).toBeTruthy();
  const snippet = page.getByRole("region", { name: "Use the gateway" });
  await expect(snippet.locator("pre")).toContainText('base_url="http://localhost:8000/gateway"');
  await expect(snippet.locator("pre")).not.toContainText("zlm_");
  await page.reload();
  await expect(row).not.toContainText("Never");

  // revoking asks first; cancel keeps it
  await row.getByRole("button", { name: "Revoke laptop" }).click();
  await page.getByRole("alertdialog", { name: "Revoke this token?" }).getByRole("button", { name: "Cancel" }).click();
  await expect(row).toBeVisible();
  await row.getByRole("button", { name: "Revoke laptop" }).click();
  await page.getByRole("alertdialog", { name: "Revoke this token?" }).getByRole("button", { name: "Revoke token" }).click();
  await expect(row).toHaveCount(0);
  await expect(tokens(page).getByRole("heading", { name: "No model tokens yet" })).toBeVisible();
  expect((await callGateway(plaintext)).status()).toBe(401);
  await page.reload();
  await expect(tokens(page).getByRole("row").filter({ hasText: "laptop" })).toHaveCount(0);
});

test("a token name is required and at most 60 characters", async ({ page }) => {
  await page.goto("/settings");
  await tokens(page).getByRole("button", { name: "Create token" }).click();
  const dialog = page.getByRole("dialog", { name: "Create a model token" });
  await expect(dialog.getByRole("button", { name: "Create token" })).toBeDisabled();
  await dialog.getByLabel("Token name").fill("x".repeat(80));
  await expect(dialog.getByLabel("Token name")).toHaveValue("x".repeat(60));
});

test("profile shows the signed-in account", async ({ page, account }) => {
  await page.goto("/settings");
  await expect(page.getByRole("region", { name: "Profile" })).toContainText(account.email);
});

for (const theme of ["light", "dark"] as const) {
  test(`settings and the token dialog pass axe (${theme})`, async ({ page }) => {
    await page.addInitScript((t) => localStorage.setItem("zl-theme", t), theme);
    await page.goto("/settings");
    await expect(tokens(page).getByRole("heading", { name: "No model tokens yet" })).toBeVisible();
    await expectNoA11yViolations(page);
    await create(page, "ci");
    await page.waitForFunction(() => document.getAnimations().every((a) => a.playState !== "running"));
    await expectNoA11yViolations(page);
    await page.getByRole("dialog", { name: "Copy your token" }).getByRole("button", { name: "Done" }).click();
    await expect(tokens(page).getByRole("row").filter({ hasText: "ci" })).toBeVisible();
    const overflow = await page.evaluate(() => document.scrollingElement!.scrollWidth - document.scrollingElement!.clientWidth);
    expect(overflow, "no horizontal scroll").toBeLessThanOrEqual(0);
    await expectNoA11yViolations(page);
  });
}
