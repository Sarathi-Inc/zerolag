import { test, expect, expectNoA11yViolations } from "./fixtures";

const SUPPORT = "/agents/customer-support-agent";

const PANELS = [
  { path: `${SUPPORT}/knowledge`, feature: "Documents and knowledge", level: "Level 4" },
  { path: `${SUPPORT}/tools`, feature: "Tools and web search", level: "Level 2" },
  { path: `${SUPPORT}/browser`, feature: "Browser tasks", level: "Level 2" },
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
    for (const line of [caps.can_build, caps.checked, caps.use, caps.history]) {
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
    for (const path of [`${SUPPORT}/knowledge`, "/integrations"]) {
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
    Attach: "Documents arrive in Level 4",
    Knowledge: "Documents arrive in Level 4",
    Tools: "Tools arrive in Level 2",
    Browser: "Browsing arrives in Level 2",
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
  await box.fill("A research helper");
  await expect(box).toHaveValue("A research helper");
});

test("overview cards say later level", async ({ page }) => {
  await page.goto(SUPPORT);
  const caps = page.getByRole("region", { name: "Agent capabilities" });
  await expect(caps.getByRole("link")).toHaveCount(6);
  for (const link of await caps.getByRole("link").all()) await expect(link).toContainText("Later level");
});
