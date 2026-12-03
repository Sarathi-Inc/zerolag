import { api } from "./api";
import type { Status } from "@/components/studio/status-chip";

/** Typed client for /api/connections. Shapes follow the API's JSON. */

export type ConnectionStatus = "pending" | "active" | "expired" | "error";
export type ConnectionKind = "composio" | "http" | "mcp";

export interface Connection {
  id: string;
  provider: ConnectionKind;
  app: string;
  label: string;
  status: ConnectionStatus;
  has_secret: boolean;
  created_at: string | null;
}

export interface CatalogApp {
  slug: string;
  name: string;
  logo_url: string | null;
  categories: string[];
  auth: "oauth" | "api_key" | "none";
}

export interface CatalogPage {
  configured: boolean;
  apps: CatalogApp[];
  next_cursor: string | null;
}

export interface CustomInput {
  kind: "http" | "mcp";
  label: string;
  /** The service's address (base_url for an API, url for an MCP server). */
  address: string;
  authHeader?: string;
  authPrefix?: string;
  secret?: string;
}

export const NOT_SET_UP = "App connections aren't set up on this Zerolag.";
export const NOT_SET_UP_HINT = "Add COMPOSIO_API_KEY to .env and restart.";

const B = "/api/connections";

export const listConnections = () => api<{ configured: boolean; connections: Connection[] }>(B);

export function catalogPath(query: string, cursor?: string | null): string {
  const p = new URLSearchParams();
  if (query.trim()) p.set("query", query.trim());
  if (cursor) p.set("cursor", cursor);
  const qs = p.toString();
  return `${B}/catalog${qs ? `?${qs}` : ""}`;
}
export const searchCatalog = (query: string, cursor?: string | null) => api<CatalogPage>(catalogPath(query, cursor));

export const connectApp = (app: string) =>
  api<{ id: string; redirect_url: string }>(`${B}/composio`, { method: "POST", body: { app } });
export const refreshConnection = (id: string) => api<Connection>(`${B}/${id}/refresh`, { method: "POST", body: {} });
export const disconnectConnection = (id: string) => api<void>(`${B}/${id}`, { method: "DELETE" });

/** The JSON the custom route takes; blank optional fields are left out. */
export function customBody(input: CustomInput): Record<string, string> {
  const body: Record<string, string> = { kind: input.kind, label: input.label.trim() };
  body[input.kind === "http" ? "base_url" : "url"] = input.address.trim();
  if (input.kind === "http") {
    if (input.authHeader?.trim()) body.auth_header = input.authHeader.trim();
    if (input.authPrefix !== undefined && input.authPrefix !== "") body.auth_prefix = input.authPrefix;
  }
  if (input.secret?.trim()) body.secret = input.secret.trim();
  return body;
}
export const addCustom = (input: CustomInput) => api<Connection>(`${B}/custom`, { method: "POST", body: customBody(input) });

// --- display ---------------------------------------------------------------------------------

/** The chip for a connection: Connected, Needs reconnecting, Connecting… or Error. */
export function statusChip(status: ConnectionStatus): { status: Status; label: string } {
  switch (status) {
    case "active":
      return { status: "connected", label: "Connected" };
    case "expired":
      return { status: "needs_attention", label: "Needs reconnecting" };
    case "pending":
      return { status: "in_progress", label: "Connecting…" };
    default:
      return { status: "failed", label: "Error" };
  }
}

export function kindLabel(kind: ConnectionKind): string {
  return kind === "http" ? "API key" : kind === "mcp" ? "MCP server" : "App";
}

/** Only apps connected through Composio can be signed in to again. */
export const canReconnect = (c: Connection) => c.provider === "composio" && c.status !== "active";

const SLUG = /^[a-z0-9][a-z0-9_-]{0,99}$/;

export type FlashSeed = { tone: "success" | "error"; slug: string | null };
export type Flash = { tone: "success" | "error"; text: string };

/** What the address says after Composio returns: ?connected=<slug> or ?failed=<slug>. Anything
 *  that isn't a plain app slug is ignored, so a crafted link can't put its own words on screen. */
export function parseFlash(params: { get(name: string): string | null }): FlashSeed | null {
  const ok = params.get("connected");
  if (ok && SLUG.test(ok)) return { tone: "success", slug: ok };
  const bad = params.get("failed");
  if (bad === "connection") return { tone: "error", slug: null };
  if (bad && SLUG.test(bad)) return { tone: "error", slug: bad };
  return null;
}

/** The notice for a seed, naming the app by its label (or "the app" when it isn't listed). */
export function flashText(seed: FlashSeed, connections: Pick<Connection, "app" | "label">[]): Flash {
  if (seed.slug === null) return { tone: "error", text: "That sign-in link didn't work. Start again from the list." };
  const name = connections.find((c) => c.app === seed.slug)?.label || "the app";
  return seed.tone === "success"
    ? { tone: "success", text: `${name} is connected.` }
    : { tone: "error", text: `${name} wasn't connected. Try again.` };
}

export function flashFor(
  params: { get(name: string): string | null },
  connections: Pick<Connection, "app" | "label">[] = [],
): Flash | null {
  const seed = parseFlash(params);
  return seed ? flashText(seed, connections) : null;
}
