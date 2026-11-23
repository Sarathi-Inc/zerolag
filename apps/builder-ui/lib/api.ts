// The REST API, as the UI calls it: through this site's /api (forwarded to the gateway),
// with the signed-in user's access token. The UI has no other back end (ADR 0013 §7).

export class ApiError extends Error {
  constructor(
    readonly status: number,
    readonly code: string,
    message: string,
    readonly body: unknown = null,
  ) {
    super(message);
  }

  /** The token is missing or expired: the user signs in again. */
  get needsSignIn(): boolean {
    return this.status === 401;
  }
}

export type TokenSource = () => Promise<string | null>;
type Fetch = typeof fetch;

export function client(token: TokenSource, base = "/api", fetchImpl: Fetch = fetch) {
  async function call<T>(method: string, path: string, body?: unknown): Promise<T> {
    const headers: Record<string, string> = { Accept: "application/json" };
    const access = await token();
    if (access) headers.Authorization = `Bearer ${access}`;
    if (body !== undefined) headers["Content-Type"] = "application/json";
    const response = await fetchImpl(`${base}${path}`, {
      method,
      headers,
      body: body === undefined ? undefined : JSON.stringify(body),
    });
    const text = await response.text();
    const data = text ? safeJson(text) : null;
    if (!response.ok) {
      const error = (data as { error?: { code?: string; message?: string } } | null)?.error;
      throw new ApiError(
        response.status,
        error?.code ?? "unknown_error",
        error?.message ?? `the API answered ${response.status}`,
        data,
      );
    }
    return data as T;
  }

  return {
    get: <T>(path: string) => call<T>("GET", path),
    post: <T>(path: string, body?: unknown) => call<T>("POST", path, body ?? {}),
  };
}

function safeJson(text: string): unknown {
  try {
    return JSON.parse(text);
  } catch {
    return { error: { code: "not_json", message: text.slice(0, 200) } };
  }
}

// --- what the gateway answers --------------------------------------------------------------

export interface WhoAmI {
  tenant_id: string;
  principal_id: string;
  kind: string;
  roles: string[];
  credential: "oidc" | "api_key";
  approver_roles: string[];
}

/** An agent's latest published version (GET /v1/agents). */
export interface AgentSummary {
  agent_id: string;
  version: string;
  spec_digest: string;
  published_by: string;
  published_at: string | null;
}
