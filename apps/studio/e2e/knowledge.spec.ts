// The whole knowledge flow against the real API: a company collection (text mode, graph off, so no
// model calls), uploads, Try it, connecting it to an agent, a per-document switch, deletion, an ontology.
import { test, expect } from "./fixtures";
import { builtProject } from "./projects";

const REFUNDS = "# Refunds\n\nCustomers may return a Zephyrium blender within 45 days for a full refund. Refunds go back to the original card.\n";
const SHIPPING = "Shipping notes\n\nParcels travel by Quillfeather courier and arrive within 6 working days. Tracking links are emailed at dispatch.\n";
const ONTOLOGY = `entity_types:
  Project:
    description: A building project run by the company.
  UnitType:
    description: A kind of home sold in a project, such as a 2 BHK.
relation_types:
  has_unit_type:
    source: Project
    target: UnitType
    description: A project offers this kind of home.
`;

const file = (name: string, text: string, mimeType = "text/plain") => ({ name, mimeType, buffer: Buffer.from(text) });

test.describe("Knowledge end to end", () => {
  test.setTimeout(180_000);

  test("create, upload, search, connect, switch off, delete, ontology", async ({ page }) => {
    const kbName = `Policies ${Date.now().toString(36)}`;
    const agentId = await builtProject(page);

    // Create a collection: it is selected, and the address names it.
    await page.goto("/knowledge");
    await expect(page.getByRole("heading", { level: 2, name: "Company terms" })).toBeVisible();
    await page.getByRole("button", { name: "New collection" }).first().click();
    await page.getByPlaceholder("For example, Company policies").fill(kbName);
    await page.getByRole("button", { name: "Create" }).click();
    await expect(page.getByRole("heading", { level: 2, name: kbName })).toBeVisible();
    await expect(page).toHaveURL(/\/knowledge\?kb=kb_/);
    const kbId = new URL(page.url()).searchParams.get("kb")!;
    const collections = page.getByRole("navigation", { name: "Collections" });
    await expect(collections.getByRole("button", { name: new RegExp(kbName) })).toHaveAttribute("aria-current", "true");
    await expect(collections.getByRole("button", { name: new RegExp(kbName) })).toContainText("No agent reads it yet");

    // An old link to the collection opens it on the Knowledge page.
    await page.goto(`/knowledge/${kbId}`);
    await expect(page).toHaveURL(new RegExp(`/knowledge\\?kb=${kbId}$`));
    await expect(page.getByRole("heading", { level: 2, name: kbName })).toBeVisible();

    // Two good files and one that Zerolag cannot read.
    await page.locator("#kb-files").setInputFiles([
      file("refunds.md", REFUNDS, "text/markdown"),
      file("shipping.txt", SHIPPING),
      file("tool.exe", "MZ not a document", "application/octet-stream"),
    ]);
    await expect(page.getByRole("list", { name: "Files that were not uploaded" })).toContainText("tool.exe");
    await expect(page.getByRole("list", { name: "Files that were not uploaded" })).toContainText("Zerolag can't read this file type yet.");

    const table = page.getByRole("table").first();
    await expect(table.getByText("Ready")).toHaveCount(2, { timeout: 180_000 });
    await expect(table.getByText(/^(Queued|Reading)$/)).toHaveCount(0, { timeout: 60_000 });
    await expect(table.getByText("Failed")).toHaveCount(0);

    await expect(page.getByText("2 documents", { exact: true })).toBeVisible();

    // Try a search finds a passage.
    const tryIt = page.getByRole("region", { name: "Try a search" });
    await tryIt.getByLabel("Question").fill("How long do I have to return a Zephyrium blender?");
    await tryIt.getByRole("button", { name: "Search" }).click();
    await expect(tryIt).toContainText("45 days");

    // The agent's Setup: connect the knowledge base.
    await page.goto(`/agents/${agentId}/setup`);
    const company = page.getByRole("region", { name: "Company knowledge" });
    await company.getByRole("button", { name: "Add company knowledge" }).click();
    await company.getByRole("button", { name: `Add ${kbName}` }).click();
    await company.getByRole("button", { name: `Show documents in ${kbName}` }).click();
    await expect(company.getByRole("switch", { name: "Use Refunds", exact: true })).toBeChecked();
    const agentTry = page.getByRole("region", { name: "Try it" });
    await agentTry.getByLabel("Question").fill("How long do I have to return a Zephyrium blender?");
    await agentTry.getByRole("button", { name: "Search" }).click();
    await expect(agentTry).toContainText("45 days");

    // Switch the refunds document off: it is no longer found.
    await company.getByRole("switch", { name: "Use Refunds", exact: true }).click();
    await expect(company.getByRole("switch", { name: "Use Refunds", exact: true })).not.toBeChecked();
    await expect(company.getByRole("switch", { name: "Use Shipping", exact: true })).toBeChecked();
    // Changing a switch refreshes Try it, which clears the box: ask again until the question sticks.
    await expect(async () => {
      await agentTry.getByLabel("Question").fill("How long do I have to return a Zephyrium blender?");
      await agentTry.getByRole("button", { name: "Search", exact: true }).click({ timeout: 2_000 });
      // The box can be cleared again when the switch's reply lands: the answer must stick.
      await expect(agentTry).toContainText("That isn't in the knowledge I have.", { timeout: 4_000 });
    }).toPass({ timeout: 20_000 });
    await expect(agentTry).not.toContainText("45 days");

    // It stays off after a reload.
    await page.reload();
    const again = page.getByRole("region", { name: "Company knowledge" });
    await again.getByRole("button", { name: `Show documents in ${kbName}` }).click();
    await expect(again.getByRole("switch", { name: "Use Refunds", exact: true })).not.toBeChecked();

    // Knowledge names the agent that reads it. Then delete it: the agent no longer lists it.
    await page.goto(`/knowledge?kb=${kbId}`);
    const list = page.getByRole("navigation", { name: "Collections" });
    await expect(list.getByRole("button", { name: new RegExp(kbName) })).toContainText("Read by");
    await page.getByRole("button", { name: `More for ${kbName}` }).click();
    await page.getByRole("menuitem", { name: "Delete collection" }).click();
    await page.getByRole("alertdialog").getByRole("button", { name: "Delete" }).click();
    await expect(page.getByRole("button", { name: new RegExp(kbName) })).toHaveCount(0);
    await page.goto(`/agents/${agentId}/setup`);
    await expect(page.getByRole("heading", { name: "Company knowledge" })).toBeVisible();
    await expect(page.getByText(kbName)).toHaveCount(0);

    // An ontology: upload, make it active, and its types show.
    await page.goto("/knowledge/ontology");
    await page.getByLabel("Ontology file").setInputFiles(file("homes.yaml", ONTOLOGY, "application/x-yaml"));
    await expect(page.getByRole("status")).toContainText("Saved as a new version.");
    await page.getByRole("status").getByRole("button", { name: "Make active" }).click();
    const types = page.getByRole("region", { name: "Entity types" });
    await expect(types).toContainText("Project");
    await expect(types).toContainText("UnitType");
  });
});
