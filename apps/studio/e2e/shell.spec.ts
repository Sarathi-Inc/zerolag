import { formReady, test, expect, expectNoA11yViolations } from "./fixtures";

const nav = (page: import("@playwright/test").Page) => page.getByRole("navigation", { name: "Main" });

test.describe("sidebar", () => {
  test.beforeEach(({}, info) => {
    test.skip(info.project.name === "mobile", "drawer on mobile");
  });

  test("sidebar order", async ({ page }) => {
    await page.goto("/home");
    // the label spans, so badge digits don't count
    await expect(nav(page).locator("[data-nav-label]")).toHaveText([
      "Home",
      "Delegate",
      "Approvals",
      "Agents",
      "Knowledge",
      "Memory",
      "Connections",
    ]);
    await expect(page.getByTestId("sidebar").getByText("Library", { exact: true })).toBeVisible();
  });

  test("active item", async ({ page }) => {
    await page.goto("/approvals");
    await expect(nav(page).getByRole("link", { name: "Approvals" })).toHaveAttribute("aria-current", "page");
    await expect(nav(page).getByRole("link", { name: "Agents" })).not.toHaveAttribute("aria-current", "page");
    await page.goto("/agents/new");
    await expect(nav(page).getByRole("link", { name: "Agents" })).toHaveAttribute("aria-current", "page");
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

  test("collapsed, a badge's count is still read out", async ({ page }) => {
    const empty = { employees: 0, working: 0, paused: 0, needs_you: 0, deployed: 0 };
    const week = { since: "", since_date: "2026-12-07", jobs_done: 0, tests_passed: 0, tests_total: 0, versions_approved: 0, reverts: 0 };
    await page.route("**/api/home", (route) =>
      route.fulfill({
        json: { needs: [{ kind: "memories", count: 1 }, { kind: "memories", count: 1 }], team: empty, week, feed: [] },
      }),
    );
    await page.goto("/usage");
    await page.getByRole("button", { name: "Collapse sidebar" }).click();
    await expect(nav(page).getByRole("link", { name: "Home, 2 waiting", exact: true })).toBeVisible();
    await expect(nav(page).getByRole("link", { name: "Agents", exact: true })).toBeVisible();
  });

  test("logo goes home", async ({ page }) => {
    await page.goto("/usage");
    await page.getByTestId("sidebar").getByRole("link", { name: /^Zerolag$/ }).click();
    await expect(page).toHaveURL(/\/home$/);
  });

  test("workspace switcher", async ({ page }) => {
    await page.goto("/home");
    await page.getByRole("button", { name: /Personal workspace/ }).click();
    await expect(page.getByRole("menuitemcheckbox", { name: "Personal workspace" })).toBeChecked();
    await expect(page.getByRole("menuitem", { name: "Teams — coming later" })).toHaveAttribute("aria-disabled", "true");
  });

  test("spend meter links to Usage", async ({ page }) => {
    await page.goto("/home");
    const meter = page.getByTestId("sidebar").getByRole("link", { name: /Today's model spend/ });
    await expect(meter).toHaveAttribute("href", "/usage");
    await expect(meter).toHaveAccessibleName(/\$\d/);
  });

  test("theme switch", async ({ page }) => {
    await page.emulateMedia({ colorScheme: "light" });
    await page.goto("/home");
    await page.getByTestId("sidebar").getByRole("button", { name: "Switch to dark theme" }).click();
    await expect(page.locator("html")).toHaveClass(/dark/);
    await page.reload();
    await expect(page.locator("html")).toHaveClass(/dark/);
    await expect(page.getByTestId("sidebar").getByRole("button", { name: "Switch to light theme" })).toBeVisible();
  });

  test("Chittansh credit", async ({ page }) => {
    await page.goto("/home");
    await expect(page.getByRole("link", { name: "A Chittansh AI project" })).toHaveAttribute("href", "https://chittansh.com");
  });

  test("no notifications bell", async ({ page }) => {
    await page.goto("/home");
    await expect(page.getByTestId("sidebar")).toBeVisible();
    await expect(page.getByRole("button", { name: "Notifications" })).toHaveCount(0);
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

test("theme switch in the drawer", async ({ page }, info) => {
  test.skip(info.project.name !== "mobile", "mobile only");
  await page.emulateMedia({ colorScheme: "light" });
  await page.goto("/home");
  await page.getByRole("button", { name: "Open menu" }).click();
  await page.getByRole("dialog").getByRole("button", { name: "Switch to dark theme" }).click();
  await expect(page.locator("html")).toHaveClass(/dark/);
  await page.reload();
  await expect(page.locator("html")).toHaveClass(/dark/);
});

test.describe("palette", () => {
  const opener = (page: import("@playwright/test").Page) => page.getByRole("button", { name: "Search or hand over" });
  const palette = (page: import("@playwright/test").Page) => page.getByRole("dialog", { name: "Search or hand over" });

  test("Ctrl+K opens it; a page name then Enter goes there", async ({ page }) => {
    await page.goto("/home");
    await expect(opener(page)).toBeVisible();
    await page.keyboard.press("Control+k");
    await expect(palette(page)).toBeVisible();
    await palette(page).getByRole("combobox").fill("usage");
    // Delegate and Make it a job come first, but the page that matches is the one selected
    await expect(palette(page).getByRole("option").nth(0)).toContainText("Delegate: “usage”");
    await expect(palette(page).getByRole("option").nth(1)).toContainText("Make it a job");
    await expect(palette(page).getByRole("option", { name: /^Usage/, selected: true })).toBeVisible();
    await page.keyboard.press("Enter");
    await expect(page).toHaveURL(/\/usage$/);
    await expect(palette(page)).toBeHidden();
  });

  test("Escape closes and returns focus to the opener", async ({ page }) => {
    await page.goto("/home");
    await opener(page).click();
    await expect(palette(page)).toBeVisible();
    await expect(palette(page).getByRole("combobox")).toBeFocused();
    await page.keyboard.press("Escape");
    await expect(palette(page)).toBeHidden();
    await expect(opener(page)).toBeFocused();
  });

  test("Make it a job fills New agent's box without starting it", async ({ page }) => {
    await page.goto("/home");
    await opener(page).click();
    await palette(page).getByRole("combobox").fill("send me a weekly summary");
    await palette(page).getByRole("option").nth(1).click();
    await expect(page).toHaveURL(/\/agents\/new\?prompt=send/);
    await expect(page.getByRole("textbox", { name: "Describe the work" })).toHaveValue("send me a weekly summary");
  });

  test("a11y palette", async ({ page }) => {
    await page.goto("/home");
    await opener(page).click();
    await expect(palette(page).getByRole("option").first()).toBeVisible();
    await expectNoA11yViolations(page);
  });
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
    // the chosen starter begins a new agent with its prompt as the first message
    await page.waitForURL(/\/agents\/new\/prj_[^/?]+$/);
    await expect(page.getByRole("log", { name: "Conversation" }).getByText(/^Build a customer FAQ assistant/)).toBeVisible();
    if (page.viewportSize()!.width < 768) await page.getByRole("button", { name: "Open menu" }).click();
    await expect(page.getByRole("button", { name: /Acme/ })).toBeVisible();
  });

});

test("onboarding skip goes to Home without starting an agent", async ({ page }) => {
  await page.goto("/onboarding");
  await page.getByLabel("Workspace name").fill("Acme");
  await page.getByRole("button", { name: "Create workspace" }).click();
  await page.getByRole("button", { name: "Skip" }).click();
  await page.getByRole("link", { name: "Go to your workspace" }).click();
  await expect(page).toHaveURL(/\/home$/);
});

test("auth split hides the art panel below 900px", async ({ page }, info) => {
  test.skip(info.project.name === "desktop", "narrow viewports only");
  await page.goto("/sign-in");
  await formReady(page);
  await expect(page.getByTestId("auth-panel")).toBeHidden();
  const box = await page.getByRole("form", { name: "Sign in" }).boundingBox();
  expect(box!.width).toBeGreaterThan(Math.min(392, page.viewportSize()!.width - 2 * 20) - 1);
});

test("auth split shows the art panel on desktop", async ({ page }, info) => {
  test.skip(info.project.name !== "desktop", "desktop only");
  await page.goto("/sign-up");
  await formReady(page);
  const panel = page.getByTestId("auth-panel");
  await expect(panel).toBeVisible();
  await expect(panel.getByRole("heading", { name: "Work you can hand over and stop checking." })).toBeVisible();
  await expect(panel.getByText("While you were away")).toBeVisible();
  await expect(panel.getByText("Undo any time")).toBeVisible();
});

test("mobile top-bar logo goes home", async ({ page }, info) => {
  test.skip(info.project.name !== "mobile", "mobile only");
  await page.goto("/usage");
  await page.getByRole("link", { name: "Zerolag", exact: true }).click();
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
