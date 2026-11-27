import { test, expect, expectNoA11yViolations } from "./fixtures";

const RESEARCH = "/agents/research-assistant";
const SUPPORT = "/agents/customer-support-agent";

test("a draft agent cannot be paused", async ({ page }) => {
  await page.goto(RESEARCH);
  await page.getByRole("button", { name: "More actions" }).click();
  await expect(page.getByRole("menuitem")).toHaveText(["Duplicate", "Delete"]);
});

test("duplicate is honest about being a prototype action", async ({ page }) => {
  await page.goto(SUPPORT);
  await page.getByRole("button", { name: "More actions" }).click();
  await page.getByRole("menuitem", { name: "Duplicate" }).click();
  await expect(page.getByText("Duplicate is a prototype action")).toBeVisible();
});

for (const theme of ["light", "dark"] as const) {
  test(`auth errors are accessible (${theme})`, async ({ page }) => {
    await page.addInitScript((t) => localStorage.setItem("zl-theme", t), theme);
    await page.goto("/sign-in");
    await page.getByRole("button", { name: "Sign in", exact: true }).click();
    await expect(page.getByText("Enter your email")).toBeVisible();
    await expectNoA11yViolations(page);

    await page.goto("/onboarding");
    await page.getByRole("button", { name: "Create workspace" }).click();
    await expect(page.getByRole("alert").first()).toBeVisible();
    await expectNoA11yViolations(page);
  });
}

test("deploy update uses the current version; first version cannot roll back", async ({ page }) => {
  await page.goto(`${SUPPORT}/versions`);
  const list = page.getByRole("list").filter({ hasText: "v1" }).first();
  await list.getByRole("listitem").last().getByRole("button", { name: /Restore/ }).click();
  const confirm = page.getByRole("alertdialog");
  await confirm.getByRole("button", { name: /Restore/ }).click();
  await expect(page.getByRole("list").first().getByRole("listitem").first()).toContainText("v4");
  await page.goto(`${SUPPORT}/deploy`);
  const dep = page.getByRole("region", { name: "Deployment" });
  await dep.getByRole("button", { name: "Update deployment" }).click();
  await page.getByRole("alertdialog").getByRole("button", { name: "Update deployment" }).click();
  await expect(page.getByText("Deployment updated to v4")).toBeVisible();
  await expect(page.getByRole("main")).toContainText("Prototype — sample data, not connected to a live API.");
});

test("settings tokens carry the prototype note", async ({ page }) => {
  await page.goto("/settings");
  await expect(page.getByText("Prototype — sample data, not connected to a live API.")).toBeVisible();
});

test("a double Enter on home creates one draft", async ({ page }) => {
  await page.goto("/home");
  const box = page.getByPlaceholder("What would you like to build?");
  await box.fill("A research helper");
  await box.press("Enter");
  await box.press("Enter").catch(() => {});
  await page.waitForURL(/\/agents\/new\/[^/]+$/);
  await expect(page.getByRole("log", { name: "Conversation" }).getByText("A research helper")).toBeVisible();
  const projects = await (await page.request.get("/api/projects")).json();
  expect(projects).toHaveLength(1);
});

test("roll back is disabled with a reason on the first version", async ({ page }) => {
  await page.goto(`${RESEARCH}/deploy`);
  await page.getByRole("button", { name: "Deploy", exact: true }).last().click();
  const dep = page.getByRole("region", { name: "Deployment" });
  await expect(dep).toContainText("v1");
  await expect(dep.getByRole("button", { name: "Roll back" })).toBeDisabled();
  await dep.getByRole("button", { name: "Roll back" }).locator("..").focus();
  await expect(page.getByRole("tooltip").first()).toContainText("Already on the first version");
});
