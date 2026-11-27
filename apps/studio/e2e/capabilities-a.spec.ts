import { test, expect, expectNoA11yViolations } from "./fixtures";
import type { Page } from "@playwright/test";

const SUPPORT = "/agents/customer-support-agent";
const TABS = ["knowledge", "tools", "browser", "skills"] as const;

const overflow = (page: Page) =>
  page.evaluate(() => document.documentElement.scrollWidth - document.documentElement.clientWidth);

async function openAddSource(page: Page) {
  await page.getByRole("button", { name: "Add source" }).first().click();
  return page.getByRole("dialog", { name: "Add source" });
}

test("knowledge lists sources", async ({ page }) => {
  await page.goto(`${SUPPORT}/knowledge`);
  await expect(page.getByRole("heading", { level: 2, name: "Knowledge sources" })).toBeVisible();
  const list = page.getByRole("list", { name: "Knowledge sources" });
  await expect(list.getByRole("listitem")).toHaveCount(3);
  await expect(list.getByRole("listitem").first()).toContainText("Product Documentation.pdf");
  await expect(list.getByRole("listitem").first()).toContainText("4.2 MB · 124 pages");
  await expect(list.getByRole("listitem").first()).toContainText("Indexed");
});

test("knowledge add website", async ({ page }) => {
  await page.addInitScript(() => localStorage.setItem("zl-sample-delay", "200"));
  await page.goto(`${SUPPORT}/knowledge`);
  await expect(page.getByRole("list", { name: "Knowledge sources" }).getByRole("listitem")).toHaveCount(3);
  const dialog = await openAddSource(page);
  await dialog.getByRole("tab", { name: "Website" }).click();
  const url = dialog.getByRole("textbox", { name: "Website URL" });
  await url.fill("not a url");
  await dialog.getByRole("button", { name: "Add website" }).click();
  await expect(dialog.getByText("Enter a valid URL")).toBeVisible();
  await url.fill("https://docs.example.com");
  await dialog.getByRole("button", { name: "Add website" }).click();
  await expect(dialog).toHaveCount(0);
  const row = page.getByRole("listitem").filter({ hasText: "docs.example.com" });
  await expect(row).toContainText("Processing");
  await expect(row).toContainText("Indexed");
});

test("knowledge upload file simulated", async ({ page }) => {
  await page.goto(`${SUPPORT}/knowledge`);
  const dialog = await openAddSource(page);
  await dialog.getByLabel("Choose a file").setInputFiles({ name: "pricing.pdf", mimeType: "application/pdf", buffer: Buffer.from("x") });
  await expect(dialog).toHaveCount(0);
  await expect(page.getByRole("listitem").filter({ hasText: "pricing.pdf" })).toContainText("Indexed");
});

test("knowledge connected source links to integrations", async ({ page }) => {
  await page.goto(`${SUPPORT}/knowledge`);
  const dialog = await openAddSource(page);
  await dialog.getByRole("tab", { name: "Connected source" }).click();
  await expect(dialog.getByRole("link", { name: /Google Drive/ })).toHaveAttribute("href", "/integrations");
});

test("knowledge remove needs confirm", async ({ page }) => {
  await page.goto(`${SUPPORT}/knowledge`);
  const row = page.getByRole("listitem").filter({ hasText: "help.acme.com" });
  await row.getByRole("button", { name: "Actions for help.acme.com" }).click();
  await expect(page.getByRole("menuitem")).toHaveText(["Re-sync", "Remove"]);
  await page.getByRole("menuitem", { name: "Remove" }).click();
  const confirm = page.getByRole("alertdialog");
  await expect(confirm.getByRole("heading", { name: "Remove this source?" })).toBeVisible();
  await confirm.getByRole("button", { name: "Cancel" }).click();
  await expect(row).toHaveCount(1);
  await row.getByRole("button", { name: "Actions for help.acme.com" }).click();
  await page.getByRole("menuitem", { name: "Remove" }).click();
  await page.getByRole("alertdialog").getByRole("button", { name: "Remove source" }).click();
  await expect(page.getByRole("listitem").filter({ hasText: "help.acme.com" })).toHaveCount(0);
});

test("knowledge retrieval settings", async ({ page }) => {
  await page.goto(`${SUPPORT}/knowledge`);
  const region = page.getByRole("region", { name: "Retrieval" });
  const sw = region.getByRole("switch", { name: "Show citations" });
  await expect(sw).toBeChecked();
  await sw.click();
  await expect(sw).not.toBeChecked();
  await region.getByRole("combobox", { name: "Results per answer" }).click();
  await page.getByRole("option", { name: "8" }).click();
  await expect(region.getByRole("combobox", { name: "Results per answer" })).toHaveText("8");
});

test("knowledge empty state", async ({ page }) => {
  await page.goto("/agents/research-assistant/knowledge");
  await expect(page.getByRole("heading", { name: "Connect a knowledge source" })).toBeVisible();
  const cta = page.getByRole("button", { name: "Add source" }).last();
  await expect(cta).toBeVisible();
  await expect(cta).toHaveAttribute("data-variant", "primary");
});

test("long URL source truncates", async ({ page }) => {
  const long = `https://example.com/${"a".repeat(180)}`;
  expect(long.length).toBe(200);
  await page.goto(`${SUPPORT}/knowledge`);
  const dialog = await openAddSource(page);
  await dialog.getByRole("tab", { name: "Website" }).click();
  await dialog.getByRole("textbox", { name: "Website URL" }).fill(long);
  await dialog.getByRole("button", { name: "Add website" }).click();
  const row = page.getByRole("listitem").filter({ hasText: "aaaaaaaaaa" });
  await expect(row).toBeVisible();
  expect(await overflow(page)).toBeLessThanOrEqual(0);
  const name = row.locator("[data-source-name]");
  const m = await name.evaluate((el) => ({ sw: el.scrollWidth, cw: el.clientWidth }));
  expect(m.sw).toBeGreaterThan(m.cw);
});

test("tools list, permissions and reconnect", async ({ page }) => {
  await page.goto(`${SUPPORT}/tools`);
  const list = page.getByRole("list", { name: "Connected tools" });
  await expect(list.getByRole("listitem")).toHaveCount(6);
  const shopify = list.getByRole("listitem").filter({ hasText: "Shopify" });
  await expect(shopify).toContainText("Connected");
  await expect(shopify).toContainText("Last used");
  await shopify.getByRole("button", { name: "Permissions for Shopify" }).click();
  await expect(page.getByRole("dialog").getByText("orders:read")).toBeVisible();
  await page.keyboard.press("Escape");
  await shopify.getByRole("button", { name: "Actions for Shopify" }).click();
  await page.getByRole("menuitem", { name: "Disconnect" }).click();
  await expect(shopify).toContainText("Disconnected");
  await shopify.getByRole("button", { name: "Actions for Shopify" }).click();
  await page.getByRole("menuitem", { name: "Reconnect" }).click();
  await expect(shopify).toContainText("Connected");
});

test("tools empty state", async ({ page }) => {
  await page.goto("/agents/research-assistant/tools");
  await expect(page.getByRole("heading", { name: "Connect a tool" })).toBeVisible();
});

test("tool secret masked", async ({ page }) => {
  const SECRET = "s3cr3t-value-123";
  await page.goto("/agents/lead-qualifier/tools");
  await page.getByRole("button", { name: "Add tool" }).first().click();
  const sheet = page.getByRole("dialog", { name: "Add a tool" });
  await sheet.getByRole("searchbox", { name: "Search tools" }).fill("webh");
  await expect(sheet.getByRole("button", { name: /Gmail/ })).toHaveCount(0);
  await sheet.getByRole("button", { name: /Webhook/ }).click();
  const secret = sheet.getByLabel("Secret");
  await expect(secret).toHaveAttribute("type", "password");
  await secret.fill(SECRET);
  await sheet.getByRole("button", { name: "Save" }).click();
  await expect(sheet).toHaveCount(0);
  const row = page.getByRole("list", { name: "Connected tools" }).getByRole("listitem").filter({ hasText: "Webhook" });
  await expect(row).toContainText("••••••••");
  await expect(page.locator("body")).not.toContainText(SECRET);
  const stored = await page.evaluate(() => JSON.stringify({ ...sessionStorage }) + JSON.stringify({ ...localStorage }));
  expect(stored).not.toContain(SECRET);
});

test("browser domain validation", async ({ page }) => {
  await page.goto(`${SUPPORT}/browser`);
  const domains = page.getByRole("region", { name: "Allowed domains" });
  const input = domains.getByRole("textbox", { name: "Add a domain" });
  await input.fill("bad domain!");
  await domains.getByRole("button", { name: "Add domain" }).click();
  await expect(domains.getByText("Enter a valid domain, like example.com")).toBeVisible();
  await expect(domains.getByRole("listitem").filter({ hasText: "bad domain!" })).toHaveCount(0);
  await input.fill("example.com");
  await domains.getByRole("button", { name: "Add domain" }).click();
  const item = domains.getByRole("listitem").filter({ hasText: "example.com" });
  await expect(item).toBeVisible();
  await item.getByRole("button", { name: "Remove example.com" }).click();
  await expect(item).toHaveCount(0);
});

test("browser settings and approval gates", async ({ page }) => {
  await page.goto(`${SUPPORT}/browser`);
  await expect(page.getByRole("switch", { name: "Enable browser use" })).toBeChecked();
  const gates = page.getByRole("region", { name: "Ask before" });
  for (const g of ["Purchases", "Payments", "Form submissions", "Sending messages"]) {
    await expect(gates.getByRole("checkbox", { name: g })).toBeChecked();
  }
  await gates.getByRole("checkbox", { name: "Form submissions" }).click();
  await expect(gates.getByRole("checkbox", { name: "Form submissions" })).not.toBeChecked();
  await expect(page.getByRole("switch", { name: "Allow downloads" })).toBeVisible();
  await expect(page.getByRole("switch", { name: "Allow uploads" })).toBeVisible();
  await expect(page.getByRole("switch", { name: "Save screenshots" })).toBeVisible();
  await expect(page.getByRole("switch", { name: "Save traces" })).toBeVisible();
  await expect(page.getByRole("list", { name: "Recent browser runs" }).getByRole("listitem").first()).toBeVisible();
  await expect(page.getByText("Credential references")).toBeVisible();
  await page.getByRole("switch", { name: "Enable browser use" }).click();
  await expect(page.getByRole("switch", { name: "Enable browser use" })).not.toBeChecked();
});

test("skills list and enable switch", async ({ page }) => {
  await page.goto(`${SUPPORT}/skills`);
  const list = page.getByRole("list", { name: "Skills" });
  await expect(list.getByRole("listitem")).toHaveCount(4);
  const row = list.getByRole("listitem").filter({ hasText: "Tone check" });
  await expect(row).toContainText("v1.0");
  const sw = row.getByRole("switch", { name: "Enable Tone check" });
  await expect(sw).toBeChecked();
  await sw.click();
  await expect(row).toContainText("Paused");
});

test("skill editor saves", async ({ page }) => {
  await page.goto("/agents/research-assistant/skills");
  await expect(page.getByRole("heading", { name: "Add a skill" })).toBeVisible();
  await page.getByRole("button", { name: "New skill" }).first().click();
  const sheet = page.getByRole("dialog", { name: "New skill" });
  await sheet.getByRole("textbox", { name: "Skill name" }).fill("Refund lookup");
  await sheet.getByRole("textbox", { name: "Description" }).fill("Finds a refund and explains its status.");
  await sheet.getByRole("textbox", { name: "Instructions" }).fill("Ask for the order number, then check the refund.");
  await sheet.getByRole("button", { name: "Test skill" }).click();
  await expect(page.getByText("Test run passed")).toBeVisible();
  await sheet.getByRole("button", { name: "Save skill" }).click();
  await expect(sheet).toHaveCount(0);
  const row = page.getByRole("list", { name: "Skills" }).getByRole("listitem").filter({ hasText: "Refund lookup" });
  await expect(row).toContainText("Enabled");
  // editing opens the same sheet with the values
  await row.getByRole("button", { name: /Refund lookup/ }).first().click();
  await expect(page.getByRole("dialog", { name: "Edit skill" }).getByRole("textbox", { name: "Skill name" })).toHaveValue("Refund lookup");
});

for (const tab of TABS) {
  test(`no horizontal scroll ${tab}`, async ({ page }) => {
    await page.goto(`${SUPPORT}/${tab}`);
    await expect(page.getByRole("heading", { level: 2 }).first()).toBeVisible();
    expect(await overflow(page)).toBeLessThanOrEqual(0);
  });

  test(`a11y ${tab}`, async ({ page }) => {
    await page.goto(`${SUPPORT}/${tab}`);
    await expect(page.getByRole("heading", { level: 2 }).first()).toBeVisible();
    await page.waitForFunction(() => document.getAnimations().every((a) => a.playState !== "running"));
    await expectNoA11yViolations(page);
  });
}

test("source stuck processing resumes after reload", async ({ page }) => {
  await page.addInitScript(() => localStorage.setItem("zl-sample-delay", "400"));
  await page.goto(`${SUPPORT}/knowledge`);
  const dialog = await openAddSource(page);
  await dialog.getByRole("tab", { name: "Website" }).click();
  await dialog.getByRole("textbox", { name: "Website URL" }).fill("https://reload.example.com");
  await dialog.getByRole("button", { name: "Add website" }).click();
  const row = page.getByRole("listitem").filter({ hasText: "reload.example.com" });
  await expect(row).toContainText("Processing");
  await page.reload();
  await expect(row).toContainText("Indexed");
});

test("unsupported file type is rejected", async ({ page }) => {
  await page.goto(`${SUPPORT}/knowledge`);
  const dialog = await openAddSource(page);
  await dialog.getByLabel("Choose a file").setInputFiles({ name: "run.exe", mimeType: "application/octet-stream", buffer: Buffer.from("x") });
  await expect(dialog.getByText("That file type isn't supported")).toBeVisible();
});
