import { test, expect, expectNoA11yViolations } from "./fixtures";
import { LATER_LEVELS } from "../lib/later-levels";

const SUPPORT = "/agents/customer-support-agent";

const PANELS = [
  { path: `${SUPPORT}/skills`, feature: "Skills", level: "Level 9" },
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
    for (const path of [`${SUPPORT}/skills`]) {
      await page.goto(path);
      await expect(page.getByRole("list", { name: "Not yet available" })).toBeVisible();
      await expectNoA11yViolations(page);
    }
  });
}

test("the composer's + menu lists what comes later, and does nothing", async ({ page }) => {
  await page.goto("/agents/new");
  await page.waitForURL(/\/agents\/new\/[\w-]+$/);
  const box = page.getByPlaceholder("Message Zerolag…");
  await expect(box).toBeFocused();
  const tips: Record<string, string> = {
    // documents are built (Level 4): these two point to where documents go
    Attach: "Add files in your agent's Knowledge tab once it's planned.",
    Knowledge: "Company documents live on the Knowledge page.",
    Browser: "to plan an AI employee",
    Skills: "Skills arrive in Level 9",
    Schedule: "to plan an AI employee",
  };
  await page.getByRole("button", { name: "Add context" }).click();
  const menu = page.getByRole("menu");
  for (const [name, tip] of Object.entries(tips)) {
    const item = menu.getByRole("menuitem", { name: new RegExp(`^${name}`) });
    await expect(item).toHaveAttribute("aria-disabled", "true");
    await expect(item).toContainText(tip);
  }
  await expect(menu.getByRole("menuitem", { name: /^Tools/ })).toHaveCount(0); // tools are live
  await menu.getByRole("menuitem", { name: /^Skills/ }).click({ force: true });
  await expect(menu).toBeVisible(); // selecting a later item keeps the menu open and changes nothing
  await page.keyboard.press("Escape");
  await expect(box).toBeFocused();
  await expect(box).toHaveValue("");
});

test("overview cards say later level, except Tools, Knowledge and Memory", async ({ page }) => {
  await page.goto(SUPPORT);
  const caps = page.getByRole("region", { name: "Agent capabilities" });
  await expect(caps.getByRole("link")).toHaveCount(4); // schedules and the browser are AI employees' now
  for (const link of await caps.getByRole("link").all()) {
    const text = (await link.textContent()) ?? "";
    if (text.startsWith("Tools") || text.startsWith("Knowledge") || text.startsWith("Memory")) await expect(link).not.toContainText("Later level");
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

test("levels on panels, overview cards and the composer's + menu match /api/capabilities", async ({ page, request }) => {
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
    ["Skills", "skills"],
  ] as const) {
    await expect(cards.getByRole("link", { name: new RegExp(`^${name}`) })).toContainText(
      `Arrives in ${levelOf(LATER_LEVELS[area].capability)}`,
    );
  }
  // and what the pages render agrees with the API
  const PAGES: Record<string, string> = {
    skills: `${SUPPORT}/skills`,
  };
  for (const [area, path] of Object.entries(PAGES)) {
    const f = LATER_LEVELS[area as keyof typeof LATER_LEVELS];
    await page.goto(path);
    await expect(page.getByRole("heading", { level: 2 }).filter({ hasText: "are coming in" })).toHaveText(
      `${f.feature} are coming in ${levelOf(f.capability)}`,
    );
  }
  await page.goto("/agents/new");
  await page.waitForURL(/\/agents\/new\/[\w-]+$/);
  await page.getByRole("button", { name: "Add context" }).click();
  for (const [item, area] of [
    ["Skills", "skills"],
  ] as const) {
    await expect(page.getByRole("menu").getByRole("menuitem", { name: new RegExp(`^${item}`) })).toContainText(
      levelOf(LATER_LEVELS[area].capability),
    );
  }
});

for (const [tab, heading] of [
  ["schedule", "Schedule"],
  ["browser", "Browser"],
] as const) {
  test(`the ${heading} tab points to AI employees, not a later level`, async ({ page }) => {
    await page.goto(`${SUPPORT}/${tab}`);
    await expect(page.getByRole("heading", { level: 2, name: heading })).toBeVisible();
    await expect(page.getByRole("main")).toContainText("Zerolag plans an AI employee for it");
    await expect(page.getByRole("heading", { name: /are coming in/ })).toHaveCount(0);
  });
}

test("the later-level panel says so when the list can't load", async ({ page }) => {
  await page.route("**/api/capabilities", (route) =>
    route.fulfill({ status: 500, json: { detail: "Zerolag hit a problem." } }),
  );
  await page.goto(`${SUPPORT}/skills`);
  const panel = page.getByRole("region", { name: "Skills are coming in Level 9" });
  await expect(panel).toBeVisible();
  await expect(panel).toContainText("Couldn't load the list just now. Reload the page to try again.");
  await expect(panel.getByRole("list")).toHaveCount(0);
  await expect(panel.locator('[aria-busy="true"]')).toHaveCount(0);
});

test("the Memory tab of a sample agent says it doesn't remember its users", async ({ page }) => {
  await page.goto(`${SUPPORT}/memory`);
  await expect(page.getByRole("main")).toContainText(
    "This agent doesn't remember its users. Ask the builder to add memory.",
  );
  await expect(page.getByRole("heading", { name: /are coming in/ })).toHaveCount(0);
});
