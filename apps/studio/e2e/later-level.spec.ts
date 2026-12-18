import { test, expect, emptyConversation } from "./fixtures";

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

test("the composer's + menu points to where things live, and Skills opens the picker", async ({ page }) => {
  await emptyConversation(page);
  const box = page.getByPlaceholder("Message Zerolag…");
  await expect(box).toBeFocused();
  const tips: Record<string, string> = {
    // documents are built (Level 4): these two point to where documents go
    Attach: "Add files in your agent's Setup once it's planned.",
    Knowledge: "Company documents live on the Knowledge page.",
    Browser: "to plan an AI employee",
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
  await expect(menu.getByRole("menuitem", { name: /^Skills/ })).not.toHaveAttribute("aria-disabled", "true"); // skills are live
  await menu.getByRole("menuitem", { name: /^Attach/ }).click({ force: true });
  await expect(menu).toBeVisible(); // selecting a pointer item keeps the menu open and changes nothing
  await page.keyboard.press("Escape");
  await expect(box).toBeFocused();
  await expect(box).toHaveValue("");
});
