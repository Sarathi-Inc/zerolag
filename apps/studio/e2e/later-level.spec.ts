import { test, expect, expectNoA11yViolations } from "./fixtures";
import { LATER_LEVELS } from "../lib/later-levels";

const SUPPORT = "/agents/customer-support-agent";

const PANELS = [
  { path: `${SUPPORT}/browser`, feature: "Browser tasks", level: "a later release" },
  { path: `${SUPPORT}/skills`, feature: "Skills", level: "Level 9" },
  { path: `${SUPPORT}/memory`, feature: "Saved memories", level: "Level 6" },
  { path: `${SUPPORT}/schedule`, feature: "Schedules", level: "Level 5" },
  { path: "/integrations", feature: "App integrations", level: "Level 5" },
];

for (const p of PANELS) {
  test(`later-level panel at ${p.path}`, async ({ page, request }) => {
    const caps = await (await request.get("/api/capabilities")).json();
    await page.goto(p.path);
    const panel = page.getByRole("region", { name: `${p.feature} are coming in ${p.level}` });
    await expect(panel).toBeVisible();
    await expect(panel).toContainText("Right now Zerolag can build:");
    for (const line of [caps.can_build, caps.tools, caps.checked, caps.use, caps.history]) {
      await expect(panel).toContainText(line);
    }
    await expect(panel).toContainText(caps.models[0]);
    const notYet = panel.getByRole("list", { name: "Not yet available" }).getByRole("listitem");
    await expect(notYet).toHaveCount(caps.not_yet.length);
    await expect(notYet.first()).toContainText(caps.not_yet[0].feature);
    await expect(panel.getByRole("button")).toHaveCount(0);
    await expect(panel.getByRole("link")).toHaveCount(0);
    // No sample data leaks through.
    await expect(page.getByRole("main")).not.toContainText("Product Documentation.pdf");
  });
}

for (const theme of ["light", "dark"] as const) {
  test(`later-level panel a11y (${theme})`, async ({ page }) => {
    await page.addInitScript((t) => localStorage.setItem("zl-theme", t), theme);
    for (const path of [`${SUPPORT}/memory`, "/integrations"]) {
      await page.goto(path);
      await expect(page.getByRole("list", { name: "Not yet available" })).toBeVisible();
      await expectNoA11yViolations(page);
    }
  });
}

test("composer chips are disabled with tooltips but focusable", async ({ page }) => {
  await page.goto("/home");
  const box = page.getByPlaceholder("What would you like to build?");
  const tips: Record<string, string> = {
    // documents are built (Level 4): these two point to where documents go
    Attach: "Add files in your agent's Knowledge tab once it's planned.",
    Knowledge: "Company documents live on the Knowledge page.",
    Browser: "Browsing arrives in a later release",
    Skills: "Skills arrive in Level 9",
    Schedule: "Schedules arrive in Level 5",
  };
  for (const [name, tip] of Object.entries(tips)) {
    const chip = page.getByRole("button", { name, exact: true });
    await expect(chip).toHaveAttribute("aria-disabled", "true");
    await chip.focus();
    await expect(page.getByRole("tooltip").first()).toContainText(tip);
    await chip.click({ force: true });
    await expect(box).toHaveValue("");
  }
  await expect(page.getByRole("button", { name: "Tools", exact: true })).toHaveCount(0); // tools are live
  await box.fill("A research helper");
  await expect(box).toHaveValue("A research helper");
});

test("overview cards say later level, except Tools and Knowledge", async ({ page }) => {
  await page.goto(SUPPORT);
  const caps = page.getByRole("region", { name: "Agent capabilities" });
  await expect(caps.getByRole("link")).toHaveCount(6);
  for (const link of await caps.getByRole("link").all()) {
    const text = (await link.textContent()) ?? "";
    if (text.startsWith("Tools") || text.startsWith("Knowledge")) await expect(link).not.toContainText("Later level");
    else await expect(link).toContainText("Later level");
  }
  await expect(caps.getByRole("link", { name: /^Tools/ })).toContainText("No tools");
  await expect(caps.getByRole("link", { name: /^Knowledge/ })).toContainText("Add documents in its Knowledge tab");
  await expect(page.getByRole("main")).not.toContainText("Level 4");
});

test("the Tools tab of an agent without tools says so", async ({ page }) => {
  await page.goto(`${SUPPORT}/tools`);
  await expect(page.getByRole("heading", { level: 2, name: "Tools" })).toBeVisible();
  await expect(page.getByText("This agent doesn't use any tools.")).toBeVisible();
  await expect(page.getByRole("heading", { name: /are coming in/ })).toHaveCount(0);
});

test("levels on panels, overview cards and composer chips match /api/capabilities", async ({ page, request }) => {
  const caps: { not_yet: { feature: string; level: string }[] } = await (await request.get("/api/capabilities")).json();
  const levelOf = (capability: string) => {
    const entry = caps.not_yet.find((n) => n.feature === capability);
    expect(entry, `"${capability}" is in not_yet`).toBeTruthy();
    return entry!.level;
  };
  // the shared map agrees with the API
  for (const [area, f] of Object.entries(LATER_LEVELS)) {
    expect(f.level, `${area} level`).toBe(levelOf(f.capability));
  }
  // the Overview first: opening a tab makes it the agent's remembered tab
  await page.goto(SUPPORT);
  const cards = page.getByRole("region", { name: "Agent capabilities" });
  for (const [name, area] of [
    ["Browser use", "browser"],
    ["Skills", "skills"],
    ["Memory", "memory"],
    ["Scheduler", "schedule"],
  ] as const) {
    await expect(cards.getByRole("link", { name: new RegExp(`^${name}`) })).toContainText(
      `Arrives in ${levelOf(LATER_LEVELS[area].capability)}`,
    );
  }
  // and what the pages render agrees with the API
  const PAGES: Record<string, string> = {
    browser: `${SUPPORT}/browser`,
    skills: `${SUPPORT}/skills`,
    memory: `${SUPPORT}/memory`,
    schedule: `${SUPPORT}/schedule`,
    integrations: "/integrations",
  };
  for (const [area, path] of Object.entries(PAGES)) {
    const f = LATER_LEVELS[area as keyof typeof LATER_LEVELS];
    await page.goto(path);
    await expect(page.getByRole("heading", { level: 2 }).filter({ hasText: "are coming in" })).toHaveText(
      `${f.feature} are coming in ${levelOf(f.capability)}`,
    );
  }
  await page.goto("/home");
  for (const [chip, area] of [
    ["Browser", "browser"],
    ["Skills", "skills"],
    ["Schedule", "schedule"],
  ] as const) {
    await page.getByRole("button", { name: chip, exact: true }).focus();
    await expect(page.getByRole("tooltip").first()).toContainText(levelOf(LATER_LEVELS[area].capability));
  }
});

test("the later-level panel says so when the list can't load", async ({ page }) => {
  await page.route("**/api/capabilities", (route) =>
    route.fulfill({ status: 500, json: { detail: "Zerolag hit a problem." } }),
  );
  await page.goto(`${SUPPORT}/memory`);
  const panel = page.getByRole("region", { name: "Saved memories are coming in Level 6" });
  await expect(panel).toBeVisible();
  await expect(panel).toContainText("Couldn't load the list just now. Reload the page to try again.");
  await expect(panel.getByRole("list")).toHaveCount(0);
  await expect(panel.locator('[aria-busy="true"]')).toHaveCount(0);
});

test("the Integrations page says it isn't available yet", async ({ page }) => {
  await page.goto("/integrations");
  await expect(page.getByText("Connections to apps like Gmail and Slack. Not available in Level 1.")).toBeVisible();
  await expect(page.getByText("Connect the systems your agents work with.")).toHaveCount(0);
});
