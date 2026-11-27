import { test as base, expect, type Page } from "@playwright/test";
import AxeBuilder from "@axe-core/playwright";

export const test = base.extend({
  page: async ({ page }, run) => {
    const errors: string[] = [];
    page.on("console", (msg) => {
      if (msg.type() !== "error") return;
      // Chrome logs a 404 document response as a console error; that is expected
      // when a test deliberately opens an unknown route.
      const isOwn404 = /status of 404/.test(msg.text()) && msg.location().url === page.url();
      if (!isOwn404) errors.push(`console.error: ${msg.text()}`);
    });
    page.on("pageerror", (err) => errors.push(`pageerror: ${err.message}`));
    await run(page);
    expect(errors, "no console errors or page errors").toEqual([]);
  },
});

export { expect };

export async function expectNoA11yViolations(page: Page) {
  const results = await new AxeBuilder({ page }).analyze();
  const bad = results.violations.filter(
    (v) => v.impact === "serious" || v.impact === "critical",
  );
  expect(
    bad.map((v) => `${v.id}: ${v.help} (${v.nodes.length} nodes)`),
    "no serious/critical a11y violations",
  ).toEqual([]);
}
