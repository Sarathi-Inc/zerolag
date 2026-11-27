import { SAMPLE_TOOLS, TOOL_CATALOG } from "../sample/tools";
import { useStudio } from "../store";
import { clone, delay } from "./delay";
import type { Tool, ToolCatalogItem } from "./types";

export async function listTools(agentId: string): Promise<Tool[]> {
  await delay();
  const s = useStudio.getState();
  const all = [...(SAMPLE_TOOLS[agentId] ?? []), ...(s.addedTools[agentId] ?? [])];
  return clone(all.map((t) => ({ ...t, ...s.toolOverrides[t.id] })));
}

export async function listToolCatalog(): Promise<ToolCatalogItem[]> {
  await delay();
  return clone(TOOL_CATALOG);
}

/**
 * Connects a tool. The secret is only checked for presence and then dropped:
 * the store keeps `secretSet`, never the value.
 */
export async function addTool(agentId: string, catalogId: string, secret: string): Promise<Tool> {
  await delay();
  const item = TOOL_CATALOG.find((c) => c.id === catalogId);
  if (!item) throw new Error("Unknown tool");
  const tool: Tool = {
    id: `tool-${Date.now().toString(36)}${Math.random().toString(36).slice(2, 6)}`,
    name: item.name,
    description: item.description,
    scopes: [...item.scopes],
    status: "connected",
    health: "healthy",
    lastUsedAt: null,
    secretSet: secret.length > 0,
  };
  useStudio.getState().addToolTo(agentId, tool);
  return clone(tool);
}

export async function setToolConnected(id: string, connected: boolean): Promise<void> {
  await delay();
  useStudio.getState().patchTool(id, { status: connected ? "connected" : "paused", health: "healthy" });
}
