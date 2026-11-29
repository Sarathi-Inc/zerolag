// A tool agent end to end: the plan lists its tools in plain words, the build's cases check
// the tool trace (used_tool, cites_url, max_tool_calls), and the Test tab answers with a
// source. The mock (e2e/mock-anthropic.mjs) plays the builder, the agent and SearXNG, so
// web_search runs through the real tool gateway without leaving this machine.
import { test, expect } from "./fixtures";
import type { Page } from "@playwright/test";

const RESEARCH_PROMPT = "Build a research agent that answers questions about recent open-source AI agent frameworks, with sources.";
const NAME = "Agent Framework Scout";
const READY_TEXT = "Your agent is ready — every test case passed.";
const SOURCE = "https://example.org/agent-frameworks-2026";

const mark = () => `[zl:${Date.now().toString(36)}${Math.random().toString(36).slice(2, 8)}:]`;
const conversation = (page: Page) => page.getByRole("log", { name: "Conversation" });
const panel = (page: Page) => page.getByTestId("prd-panel");

test.setTimeout(90_000);

test("a research agent: the plan shows its tools, the build passes tool checks, the Test tab cites a source", async ({
  page,
}, info) => {
  test.skip(info.project.name !== "desktop", "one viewport is enough for this flow");
  await page.goto("/agents/new");
  await page.waitForURL(/\/agents\/new\/[\w-]+$/);
  const box = page.getByPlaceholder("Message Zerolag Agent Studio…");
  await box.fill(`${RESEARCH_PROMPT} ${mark()}`);
  await box.press("Enter");

  const prd = panel(page);
  await expect(prd).toBeVisible();
  await expect(prd.getByRole("heading", { name: NAME })).toBeVisible();
  await expect(prd.getByRole("term").filter({ hasText: /^Tools$/ })).toBeVisible();
  await expect(prd.getByTestId("prd-field-tools").getByRole("listitem")).toHaveText(["Search the web"]);
  await expect(prd.getByText("web_search", { exact: true })).toHaveCount(0);

  await prd.getByRole("button", { name: "Approve" }).click();
  const card = conversation(page).getByRole("region", { name: "Build" });
  await expect(card.getByText(READY_TEXT)).toBeVisible({ timeout: 60_000 });
  const cases = page.getByRole("list", { name: "Test cases" }).getByRole("listitem");
  await expect(cases).toHaveCount(3);
  for (let i = 0; i < 3; i++) await expect(cases.nth(i)).toContainText("Passed");

  // the overview's Tools card and the Tools tab list the plan's tools in plain words
  const id = page.url().split("/").at(-1)!;
  await page.goto(`/agents/${id}`);
  const toolsCard = page.getByRole("region", { name: "Agent capabilities" }).getByRole("link", { name: /^Tools/ });
  await expect(toolsCard).toContainText("Search the web");
  await expect(toolsCard).not.toContainText("Later level");
  await page.goto(`/agents/${id}/tools`);
  await expect(page.getByRole("list", { name: "Agent tools" }).getByRole("listitem")).toHaveText(["Search the web"]);

  // the built agent searches, then answers with the page it found
  await page.goto(`/agents/${id}/test`);
  await page.getByRole("button", { name: "Start a test session" }).click();
  const chatBox = page.getByRole("textbox", { name: `Message ${NAME}…` });
  await expect(chatBox).toBeVisible({ timeout: 30_000 });
  await chatBox.fill("Which open-source agent frameworks came out recently?");
  await chatBox.press("Enter");
  await expect(page.getByRole("log", { name: "Test conversation" })).toContainText(SOURCE, { timeout: 30_000 });
});
