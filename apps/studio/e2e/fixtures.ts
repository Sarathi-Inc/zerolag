import { test as base, expect, type Page } from "@playwright/test";
import AxeBuilder from "@axe-core/playwright";

let counter = 0;

/** A fresh email per call: tests never share accounts and never truncate the DB. */
export function uniqueEmail(prefix = "e2e") {
  counter += 1;
  return `${prefix}-${Date.now().toString(36)}-${process.pid}-${counter}-${Math.random().toString(36).slice(2, 8)}@example.com`;
}

export const PASSWORD = "correct-horse-battery";

export const test = base.extend<{ signedIn: boolean; account: { email: string; password: string } }>({
  // Most specs assume a signed-in user. Opt out with `test.use({ signedIn: false })`.
  signedIn: [true, { option: true }],
  account: async ({}, run) => run({ email: uniqueEmail(), password: PASSWORD }),
  page: async ({ page, context, signedIn, account }, run) => {
    if (signedIn) {
      // Sign up through the API (same origin via the Next rewrite); the cookie lands in the context.
      const res = await context.request.post("/api/auth/signup", {
        data: { email: account.email, password: account.password },
      });
      expect(res.status(), "signup for the signed-in fixture").toBe(201);
    }
    const errors: string[] = [];
    page.on("console", (msg) => {
      if (msg.type() !== "error") return;
      // Chrome logs a 404 document response as a console error; that is expected
      // when a test deliberately opens an unknown route.
      const isOwn404 = /status of 404/.test(msg.text()) && msg.location().url === page.url();
      // Chrome also logs every expected 401/404/409/429/500/502 API response as a console error.
      const isAuthStatus = /status of (401|404|409|429|500|502)/.test(msg.text()) && msg.location().url.includes("/api/");
      if (!isOwn404 && !isAuthStatus) errors.push(`console.error: ${msg.text()}`);
    });
    page.on("pageerror", (err) => errors.push(`pageerror: ${err.message}`));
    await run(page);
    expect(errors, "no console errors or page errors").toEqual([]);
  },
});

export { expect };

export async function expectNoA11yViolations(page: Page) {
  // entrance animations and colour transitions (a theme switch) done, so contrast is measured on
  // final colours; looping animations never end, so they're left out
  await page.waitForFunction(() =>
    document
      .getAnimations()
      .filter((a) => a.effect?.getComputedTiming().endTime !== Infinity)
      .every((a) => a.playState !== "running"),
  );
  const results = await new AxeBuilder({ page }).analyze();
  const bad = results.violations.filter(
    (v) => v.impact === "serious" || v.impact === "critical",
  );
  expect(
    bad.map((v) => `${v.id}: ${v.help} (${v.nodes.length} nodes)`),
    "no serious/critical a11y violations",
  ).toEqual([]);
}

/** Auth forms mark themselves once React is attached; fill them only after. */
export async function formReady(page: Page) {
  await page.locator("form[data-hydrated]").waitFor();
}

/** New agent (`/agents/new`): describe the work in its box and start; lands on the conversation,
 *  which sends the words as its first message. */
export async function describeNewAgent(page: Page, text: string) {
  await page.goto("/agents/new");
  const box = page.getByRole("textbox", { name: "Describe the work" });
  await box.fill(text);
  await box.press("Enter");
  await page.waitForURL(/\/agents\/new\/[^/?]+$/);
}

/** An empty builder conversation, made through the API (New agent never makes one). */
export async function emptyConversation(page: Page): Promise<string> {
  const res = await page.request.post("/api/projects", { data: {} });
  expect(res.status()).toBe(201);
  const { id } = (await res.json()) as { id: string };
  await page.goto(`/agents/new/${id}`);
  return id;
}
