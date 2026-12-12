// The Memory page against the real API (no model calls): add, filter by group, pin, edit, delete,
// and the side column. Plus Knowledge's and Memory's layout at phone width and their a11y.
import { test, expect, expectNoA11yViolations } from "./fixtures";

test.describe("Memory", () => {
  test("add, filter by group, pin, edit and delete a memory", async ({ page }) => {
    const text = `Replies in plain sentences ${Date.now().toString(36)}`;
    await page.goto("/memory");
    await expect(page.getByRole("heading", { level: 2, name: "What it remembers" })).toBeVisible();
    await expect(page.getByText(/^Memories kept: \d+ of 500$/)).toBeVisible();

    // Add one as "How you like things".
    const form = page.getByRole("form", { name: "Add a memory" });
    await form.getByRole("textbox", { name: "Add a memory" }).fill(text);
    await form.getByRole("combobox", { name: "Kind" }).click();
    await page.getByRole("option", { name: "How you like things" }).click();
    await form.getByRole("button", { name: "Add" }).click();
    const list = page.getByRole("list", { name: "Memories" });
    const item = list.getByRole("listitem").filter({ hasText: text });
    await expect(item).toContainText("How you like things");
    await expect(item).toContainText("You added this");

    // The group filter: it shows under its group, not under People.
    const show = page.getByRole("group", { name: "Show" });
    await show.getByRole("button", { name: "People" }).click();
    await expect(show.getByRole("button", { name: "People" })).toHaveAttribute("aria-pressed", "true");
    await expect(page.getByText(text)).toHaveCount(0);
    await show.getByRole("button", { name: "How you like things" }).click();
    await expect(item).toBeVisible();
    await show.getByRole("button", { name: "All" }).click();

    // One you wrote is locked: it is always used, so it has no Pin.
    await expect(item.getByText("Locked (you wrote it)")).toHaveCount(1);
    await expect(item.getByRole("button", { name: /Pin/ })).toHaveCount(0);

    // Edit it in place.
    await item.getByRole("button", { name: "Edit" }).click();
    await page.getByRole("textbox", { name: "Memory text" }).fill(`${text}, always`);
    await page.getByRole("button", { name: "Save" }).click();
    const edited = list.getByRole("listitem").filter({ hasText: `${text}, always` });
    await expect(edited).toBeVisible();

    // Delete it.
    await edited.getByRole("button", { name: "Delete" }).click();
    await page.getByRole("alertdialog").getByRole("button", { name: "Delete" }).click();
    await expect(page.getByText(`${text}, always`)).toHaveCount(0);
  });

  test("the side column: on/off, sensitive topics, your data, kept somewhere else", async ({ page }) => {
    await page.goto("/memory");
    const side = page.getByRole("complementary", { name: "Memory settings" });
    await expect(side.getByRole("switch", { name: /Remember things about me/ })).toBeVisible();
    await expect(side.getByRole("switch", { name: /Include sensitive topics/ })).toBeVisible();
    await expect(side.getByRole("link", { name: "Export (JSON)" })).toBeVisible();
    await expect(side.getByRole("button", { name: "Delete everything" })).toBeVisible();
    await expect(side.getByRole("heading", { name: "Kept somewhere else" })).toBeVisible();
    await expect(side.getByRole("link", { name: "Knowledge" })).toHaveAttribute("href", "/knowledge");
  });
});

for (const path of ["/knowledge", "/memory"]) {
  test(`no horizontal scroll at 390px on ${path}`, async ({ page }) => {
    await page.setViewportSize({ width: 390, height: 844 });
    await page.goto(path);
    await expect(page.getByRole("heading", { level: 1 })).toBeVisible();
    const over = await page.evaluate(() => document.documentElement.scrollWidth > document.documentElement.clientWidth);
    expect(over).toBe(false);
  });
  test(`a11y ${path}`, async ({ page }) => {
    await page.goto(path);
    await expect(page.getByRole("heading", { level: 1 })).toBeVisible();
    await expect(page.getByRole("heading", { level: 2 }).first()).toBeVisible();
    await expectNoA11yViolations(page);
  });
}
