import { api } from "./api";
import { appName } from "./approvals";
import { audienceBody, type AudienceValue, type ShareAudience } from "./data/sharing";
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
  /** The owner's agents allowed to use this app (only on the list; absent on older APIs). */
  used_by?: AgentRef[];
  /** The app's logo, for catalogue apps (only on the list; null when unknown). */
  logo_url?: string | null;
}

export interface AgentRef {
  agent_id: string;
  name: string;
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

/** Expired or broken accounts go first, under "Needs attention". */
export const needsAttention = (c: Pick<Connection, "status">) => c.status === "expired" || c.status === "error";

/** "A", "A and B", "A, B and C". */
export function nameList(names: string[]): string {
  if (names.length <= 1) return names[0] ?? "";
  return `${names.slice(0, -1).join(", ")} and ${names[names.length - 1]}`;
}

/** What a Needs attention row says about the account. */
export function attentionTitle(c: Pick<Connection, "label" | "status">): string {
  return c.status === "expired" ? `${c.label}: sign-in expired` : `${c.label}: not working`;
}

/** Who has stopped because of it, or that nothing depends on it. */
export function attentionText(c: Pick<Connection, "used_by" | "provider">): string {
  const names = (c.used_by ?? []).map((u) => u.name);
  const fix = c.provider === "composio" ? "Reconnect it to carry on." : "Remove it and add it again to carry on.";
  if (names.length === 0) return `No agent uses it yet. ${fix}`;
  return `${nameList(names)} can't use it until then. ${fix}`;
}

/** The confirm text on Disconnect, naming who would stop working. */
export function disconnectText(c: Pick<Connection, "used_by">): string {
  const names = (c.used_by ?? []).map((u) => u.name);
  if (names.length === 0) return "No agent uses it. You can connect it again later.";
  const verb = names.length === 1 ? "uses" : "use";
  return `${nameList(names)} ${verb} it and will stop being able to. You can connect it again later.`;
}

/** The note beside "App accounts": "3 accounts in 2 apps". */
export function accountsNote(list: Pick<Connection, "app">[]): string {
  const n = list.length;
  const apps = new Set(list.map((c) => c.app)).size;
  return `${n} ${n === 1 ? "account" : "accounts"} in ${apps} ${apps === 1 ? "app" : "apps"}`;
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

// --- sharing a connection (Level 10, plan 4): the owner's ---------------------------------------

export type ConnectionLevel = "read" | "draft" | "act";
export const LEVEL_LABELS: Record<ConnectionLevel, string> = { read: "Read only", draft: "Draft", act: "Act (each action approved)" };
export const LEVEL_HELP: Record<ConnectionLevel, string> = {
  read: "They can look things up. Nothing is written.",
  draft: "They can also prepare drafts. Each draft asks the person who used it.",
  act: "They can also act in your name. Every action asks the approver first.",
};
export const APPROVER_LABEL = "Who approves actions";
export const APPROVER_ME = "Me";
export const SHARED_WITH_YOU = "Shared with you";
export const SHARE_LINE = "Colleagues' Delegate and AI employees use it as you. They never see your sign-in. Withdraw it any time.";
export const CALLS_TITLE = "Used by colleagues";
export const NO_CALLS = "No one has used it yet.";

export interface ConnectionShares {
  audiences: ShareAudience[];
  shares: { id: string; audience_kind: "organisation" | "department"; audience_id: string; name: string; level: ConnectionLevel; approver_id: string | null; approver_email: string | null }[];
  /** what colleagues did through it: who, what and how it went (never the arguments) */
  calls: { by: string; action: string; risk: string; outcome: string; at: string | null }[];
}
export interface SharedConnection {
  id: string;
  app: string;
  label: string;
  shared_by: string;
  level: ConnectionLevel;
  /** who approves its actions (the owner when none is named) */
  approver: string;
}

export const levelOf = (s: { shares: { level: string }[] }): ConnectionLevel => (s.shares[0]?.level as ConnectionLevel | undefined) ?? "read";
/** The approver picker's value: "me" is the owner (no named approver). */
export const approverBody = (v: string): string | null => (v === "me" ? null : v);
/** The PUT body: the approver counts only for act. */
export function shareBody(v: AudienceValue, level: ConnectionLevel, approverId: string | null) {
  return { audience: audienceBody(v), level, approver_id: v !== "only_me" && level === "act" ? approverId : null };
}
export const getConnectionShares = (id: string) => api<ConnectionShares>(`${B}/${encodeURIComponent(id)}/shares`);
export const setConnectionShares = (id: string, v: AudienceValue, level: ConnectionLevel, approverId: string | null) =>
  api<ConnectionShares>(`${B}/${encodeURIComponent(id)}/shares`, { method: "PUT", body: shareBody(v, level, approverId) });
export const getSharedConnections = () => api<{ shared: SharedConnection[] }>(`${B}/shared`).then((r) => r.shared);

/** "p@x.co: Gmail send email (send), ok, 2026-12-21" */
export function callLine(c: ConnectionShares["calls"][number]): string {
  const [app, ...rest] = c.action.split("_");
  const action = rest.length ? `${appName(app.toLowerCase())} ${rest.join(" ").toLowerCase()}` : appName(app.toLowerCase());
  return `${c.by}: ${action} (${c.risk}), ${c.outcome}${c.at ? `, ${c.at.slice(0, 10)}` : ""}`;
}

/** What the Shared with you row says: who shared it, at which level, who approves. */
export function sharedConnectionLine(s: SharedConnection): string {
  const parts = [`Shared by ${s.shared_by}`, LEVEL_LABELS[s.level] ?? s.level];
  if (s.level === "act" && s.approver && s.approver !== s.shared_by) parts.push(`Approved by ${s.approver}`);
  return parts.join(" · ");
}

/** Who it is shared with now (one audience at a time). */
export function connectionAudience(s: Pick<ConnectionShares, "shares">): AudienceValue {
  const first = s.shares[0];
  if (!first) return "only_me";
  return first.audience_kind === "organisation" ? "organisation" : `dep:${first.audience_id}`;
}
