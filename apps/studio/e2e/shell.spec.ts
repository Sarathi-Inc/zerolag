import { formReady, test, expect, expectNoA11yViolations } from "./fixtures";

const nav = (page: import("@playwright/test").Page) => page.getByRole("navigation", { name: "Main" });

test.describe("sidebar", () => {
  test.beforeEach(({}, info) => {
    test.skip(info.project.name === "mobile", "drawer on mobile");
  });

  test("sidebar order", async ({ page }) => {
    await page.goto("/home");
    await expect(nav(page).getByRole("link")).toHaveText([
      "New agent",
      "Agents",
      "Templates",
      "Integrations",
      "Usage",
      "Settings",
    ]);
  });

  test("active item", async ({ page }) => {
    await page.goto("/usage");
    await expect(nav(page).getByRole("link", { name: "Usage" })).toHaveAttribute("aria-current", "page");
    await expect(nav(page).getByRole("link", { name: "Agents" })).not.toHaveAttribute("aria-current", "page");
  });

  test("collapse persists", async ({ page }) => {
    await page.goto("/home");
    const aside = page.getByTestId("sidebar");
    await expect(aside).toHaveCSS("width", "240px");
    await page.getByRole("button", { name: "Collapse sidebar" }).click();
    await expect(aside).toHaveCSS("width", "68px");
    await page.reload();
    await expect(aside).toHaveCSS("width", "68px");
    await expect(page.getByRole("button", { name: "Expand sidebar" })).toBeVisible();
    await page.getByRole("button", { name: "Expand sidebar" }).click();
    await expect(aside).toHaveCSS("width", "240px");
  });

  test("logo goes home", async ({ page }) => {
    await page.goto("/usage");
    await page.getByTestId("sidebar").getByRole("link", { name: /Zerolag Agent Studio/ }).click();
    await expect(page).toHaveURL(/\/home$/);
  });

  test("workspace switcher and notifications", async ({ page }) => {
    await page.goto("/home");
    await page.getByRole("button", { name: /Personal workspace/ }).click();
    await expect(page.getByRole("menuitemcheckbox", { name: "Personal workspace" })).toBeChecked();
    await expect(page.getByRole("menuitem", { name: "Teams — coming later" })).toHaveAttribute("aria-disabled", "true");
    await page.keyboard.press("Escape");
    await page.getByRole("button", { name: "Notifications" }).click();
    // Level 1 sends no notifications: the popover says so rather than showing samples
    await expect(page.getByRole("dialog")).toContainText("You're all caught up.");
    await expect(page.getByRole("dialog").getByRole("listitem")).toHaveCount(0);
  });
});

test("mobile drawer", async ({ page }, info) => {
  test.skip(info.project.name !== "mobile", "mobile only");
  await page.goto("/home");
  await expect(page.getByTestId("sidebar")).toBeHidden();
  await page.getByRole("button", { name: "Open menu" }).click();
  await page.getByRole("dialog").getByRole("link", { name: "Agents" }).click();
  await expect(page).toHaveURL(/\/agents$/);
  await expect(page.getByRole("dialog")).toBeHidden();
});

test("theme switch", async ({ page, account }) => {
  await page.emulateMedia({ colorScheme: "light" });
  await page.goto("/home");
  const open = async () => {
    if (page.viewportSize()!.width < 768) await page.getByRole("button", { name: "Open menu" }).click();
    await page.getByRole("button", { name: new RegExp(account.email.slice(0, 12)) }).click();
  };
  await open();
  await page.getByRole("menuitemradio", { name: "Dark" }).click();
  await expect(page.locator("html")).toHaveClass(/dark/);
  await page.reload();
  await expect(page.locator("html")).toHaveClass(/dark/);
});

test("user menu signs out", async ({ page, account }) => {
  await page.goto("/home");
  if (page.viewportSize()!.width < 768) await page.getByRole("button", { name: "Open menu" }).click();
  await page.getByRole("button", { name: new RegExp(account.email.slice(0, 12)) }).click();
  await expect(page.getByRole("menuitem", { name: "Profile" })).toBeVisible();
  await page.getByRole("menuitem", { name: "Sign out" }).click();
  await expect(page).toHaveURL(/\/sign-in$/);
});

test.describe("signed out", () => {
  test.use({ signedIn: false });

  test("sign-in validates then enters", async ({ page, account }) => {
    await page.request.post("/api/auth/signup", { data: account });
    await page.context().clearCookies();
    await page.goto("/sign-in");
    await formReady(page);
    await expect(page.getByRole("heading", { name: "Welcome back" })).toBeVisible();
    await page.getByRole("button", { name: "Sign in", exact: true }).click();
    await expect(page.getByText("Enter your email")).toBeVisible();
    await expect(page.getByText("Enter your password")).toBeVisible();
    await page.getByLabel("Email").fill("nope");
    await page.getByRole("button", { name: "Sign in", exact: true }).click();
    await expect(page.getByText("Enter a valid email")).toBeVisible();
    await page.getByLabel("Email").fill(account.email);
    await page.getByLabel("Password", { exact: true }).fill(account.password);
    await page.getByRole("button", { name: "Show password" }).click();
    await expect(page.getByLabel("Password", { exact: true })).toHaveAttribute("type", "text");
    await page.getByRole("button", { name: "Sign in", exact: true }).click();
    await expect(page).toHaveURL(/\/home$/);
  });

  test("sign-up → onboarding → home", async ({ page, account }) => {
    await page.goto("/sign-up");
    await formReady(page);
    await page.getByRole("button", { name: "Create account" }).click();
    await expect(page.getByText("Enter your name")).toBeVisible();
    await page.getByLabel("Full name").fill("Aankit Roy");
    await page.getByLabel("Work email").fill(account.email);
    await page.getByLabel("Password", { exact: true }).fill(account.password);
    await page.getByRole("button", { name: "Create account" }).click();
    await expect(page).toHaveURL(/\/onboarding$/);

    await page.getByLabel("Workspace name").fill("Acme");
    await expect(page.getByLabel("Workspace URL")).toHaveValue("acme");
    await expect(page.getByText(".zerolag.app")).toBeVisible();
    await page.getByLabel("Workspace URL").fill("acme-hq");
    await page.getByLabel("Workspace name").fill("Acme");
    await expect(page.getByLabel("Workspace URL")).toHaveValue("acme-hq");
    await page.getByLabel("Workspace URL").fill("acme");
    await page.getByRole("button", { name: "Create workspace" }).click();

    await expect(page.getByRole("heading", { name: "What will you build first?" })).toBeVisible();
    await expect(page.getByRole("radio")).toHaveCount(4);
    await page.getByRole("radio", { name: /Customer FAQ assistant/ }).click();
    await page.getByRole("button", { name: "Continue" }).click();

    await expect(page.getByRole("heading", { name: "You're all set" })).toBeVisible();
    await page.getByRole("link", { name: "Go to your workspace" }).click();
    await expect(page).toHaveURL(/\/home\?prompt=Build%20a%20customer%20FAQ%20assistant/);
    await expect(page.getByPlaceholder("What would you like to build?")).toHaveValue(/^Build a customer FAQ assistant/);
    if (page.viewportSize()!.width < 768) await page.getByRole("button", { name: "Open menu" }).click();
    await expect(page.getByRole("button", { name: /Acme/ })).toBeVisible();
  });

});

test("onboarding skip leaves the composer empty", async ({ page }) => {
  await page.goto("/onboarding");
  await page.getByLabel("Workspace name").fill("Acme");
  await page.getByRole("button", { name: "Create workspace" }).click();
  await page.getByRole("button", { name: "Skip" }).click();
  await page.getByRole("link", { name: "Go to your workspace" }).click();
  await expect(page).toHaveURL(/\/home$/);
});

test("auth split hides left panel on mobile", async ({ page }, info) => {
  test.skip(info.project.name !== "mobile", "mobile only");
  await page.goto("/sign-in");
  await formReady(page);
  await expect(page.getByTestId("auth-panel")).toBeHidden();
  const box = await page.getByRole("form", { name: "Sign in" }).boundingBox();
  expect(box!.width).toBeGreaterThan(390 - 2 * 24 - 1);
});

test("auth split shows left panel from tablet up", async ({ page }, info) => {
  test.skip(info.project.name === "mobile", "not mobile");
  await page.goto("/sign-up");
  await formReady(page);
  await expect(page.getByTestId("auth-panel")).toBeVisible();
  await expect(page.getByText("No credit card required")).toBeVisible();
});

test("mobile top-bar logo goes home", async ({ page }, info) => {
  test.skip(info.project.name !== "mobile", "mobile only");
  await page.goto("/usage");
  await page.getByRole("link", { name: "Zerolag Agent Studio" }).click();
  await expect(page).toHaveURL(/\/home$/);
});

test("unknown route shows 404", async ({ page }) => {
  const res = await page.goto("/definitely-not-here");
  expect(res?.status()).toBe(404);
  await expect(page.getByRole("heading", { name: /couldn.t find/i })).toBeVisible();
  await page.getByRole("link", { name: "Back to home" }).click();
  await expect(page).toHaveURL(/\/home$/);
});

for (const scheme of ["light", "dark"] as const) {
  for (const path of ["/home", "/sign-in", "/sign-up", "/onboarding", "/no-such-page"]) {
    test(`a11y ${path} (${scheme})`, async ({ page }) => {
      await page.emulateMedia({ colorScheme: scheme });
      await page.goto(path);
      await expect(page.locator("h1").first()).toBeVisible();
      await expectNoA11yViolations(page);
    });
  }
}
