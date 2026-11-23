// Connections (#216): the accounts and keys agents use, and which ones an agent is bound to.

export interface Connector {
  id: string;
  version: string;
  title: string;
  description: string;
  auth: "oauth2" | "api_key" | "basic";
  scopes: string[];
}

export interface Connection {
  id: string;
  connector_id: string;
  auth_type: string;
  display_name: string;
  owner_principal_id: string | null;
  shared_with: string[] | null;
  created_by: string;
  scopes: string[];
  status: "pending" | "active" | "needs_reauth" | "revoked" | "error";
  status_reason: string | null;
  health: string;
  created_at: string;
  last_used_at: string | null;
  shared: boolean;
  can_manage: boolean;
  can_use: boolean;
}

/** POST /v1/connections: an OAuth connector answers where to send the person. */
export interface Connected {
  connection: Connection;
  authorize_url?: string;
}

/** The connectors a spec uses that need a connection: {its name in the spec: connector}. */
export function specConnectors(spec: { connectors?: Record<string, { connector_id?: string }> }) {
  const out: Record<string, string> = {};
  for (const [name, use] of Object.entries(spec.connectors ?? {})) {
    if (use?.connector_id && use.connector_id !== "platform") out[name] = use.connector_id;
  }
  return out;
}

/** The spec's connectors that have no binding yet: a run would be refused. */
export function unbound(needed: Record<string, string>, bindings: Record<string, string>) {
  return Object.keys(needed)
    .filter((name) => !bindings[name])
    .sort();
}

/** Who a connection is for, as a person would say it. */
export function whoFor(c: Connection, me: string): string {
  if (!c.shared) return c.owner_principal_id === me ? "You" : (c.owner_principal_id ?? "");
  return c.shared_with === null ? "Everyone in the tenant" : `Shared with ${c.shared_with.join(", ")}`;
}

/** What a status means, and what to do about it. */
export function statusText(c: Connection): string {
  switch (c.status) {
    case "active":
      return "Connected";
    case "pending":
      return "Sign-in not finished";
    case "needs_reauth":
      return "Sign in again: the provider stopped accepting it";
    case "error":
      return `Failed: ${c.status_reason ?? "the sign-in didn't finish"}`;
    case "revoked":
      return "Revoked";
  }
}

/** The callback page's query: the provider's answer. */
export function callbackParams(search: string) {
  const query = new URLSearchParams(search);
  const error = query.get("error");
  if (error) {
    const said = query.get("error_description");
    return { error: said ? `${error}: ${said}` : error } as const;
  }
  const code = query.get("code");
  const state = query.get("state");
  if (!code || !state) return { error: "The provider didn't send the sign-in back." } as const;
  return { code, state } as const;
}
