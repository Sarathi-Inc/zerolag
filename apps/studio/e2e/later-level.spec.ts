import { test, expect, emptyConversation } from "./fixtures";
import { LATER_LEVELS } from "../lib/later-levels";

const SUPPORT = "/agents/customer-support-agent";

// An agent's old Skills, Browser and Schedule placeholder tabs are gone: their URLs open Setup.
for (const tab of ["skills", "browser", "schedule"]) {
  test(`the old ${tab} tab opens Setup`, async ({ page }) => {
    await page.goto(`${SUPPORT}/${tab}`);
    await expect(page).toHaveURL(`${SUPPORT}/setup`);
    await expect(page.getByRole("heading", { level: 2, name: "About this agent" })).toBeVisible();
    await expect(page.getByRole("heading", { name: /are coming in/ })).toHaveCount(0);
  });
}

test("the composer's + menu lists what comes later, and does nothing", async ({ page }) => {
  await emptyConversation(page);
  const box = page.getByPlaceholder("Message Zerolag…");
  await expect(box).toBeFocused();
  const tips: Record<string, string> = {
    // documents are built (Level 4): these two point to where documents go
    Attach: "Add files in your agent's Setup once it's planned.",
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

test("levels in the composer's + menu match /api/capabilities", async ({ page, request }) => {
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
  await emptyConversation(page);
  await page.getByRole("button", { name: "Add context" }).click();
  for (const [item, area] of [
    ["Skills", "skills"],
  ] as const) {
    await expect(page.getByRole("menu").getByRole("menuitem", { name: new RegExp(`^${item}`) })).toContainText(
      levelOf(LATER_LEVELS[area].capability),
    );
  }
});
