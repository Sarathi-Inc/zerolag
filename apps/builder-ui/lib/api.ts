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
  async function send(
    method: string,
    path: string,
    { body, raw, accept = "application/json" }: { body?: unknown; raw?: { data: Blob; type: string }; accept?: string } = {},
  ): Promise<Response> {
    // The gateway records where a conversation was started (ADR 0020 §3): here, the UI.
    const headers: Record<string, string> = { Accept: accept, "X-Agent-Builder-Client": "ui" };
    const access = await token();
    if (access) headers.Authorization = `Bearer ${access}`;
    if (raw) headers["Content-Type"] = raw.type;
    else if (body !== undefined) headers["Content-Type"] = "application/json";
    const response = await fetchImpl(`${base}${path}`, {
      method,
      headers,
      body: raw ? raw.data : body === undefined ? undefined : JSON.stringify(body),
    });
    if (!response.ok) {
      const text = await response.text();
      const data = text ? safeJson(text) : null;
      const error = (data as { error?: { code?: string; message?: string } } | null)?.error;
      throw new ApiError(
        response.status,
        error?.code ?? "unknown_error",
        error?.message ?? `the API answered ${response.status}`,
        data,
      );
    }
    return response;
  }

  async function call<T>(
    method: string,
    path: string,
    body?: unknown,
    raw?: { data: Blob; type: string },
  ): Promise<T> {
    const text = await (await send(method, path, { body, raw })).text();
    return (text ? safeJson(text) : null) as T;
  }

  return {
    get: <T>(path: string) => call<T>("GET", path),
    post: <T>(path: string, body?: unknown) => call<T>("POST", path, body ?? {}),
    put: <T>(path: string, body: unknown) => call<T>("PUT", path, body),
    del: <T>(path: string) => call<T>("DELETE", path),
    patch: <T>(path: string, body: unknown) => call<T>("PATCH", path, body),
    /** A file as the request body, with its own Content-Type (#219). */
    upload: <T>(path: string, data: Blob, type: string) =>
      call<T>("POST", path, undefined, { data, type }),
    /** A file's bytes, and the name the gateway gives it (#271): fetched with the access
     *  token, which a plain link can't carry. */
    download: async (path: string): Promise<{ blob: Blob; name: string }> => {
      const response = await send("GET", path, { accept: "*/*" });
      return { blob: await response.blob(), name: attachmentName(response.headers.get("Content-Disposition")) };
    },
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

// --- the builder (ADR 0013 §3, §6) ---------------------------------------------------------

export interface SessionSummary {
  id: string;
  title: string | null;
  status: "open" | "published" | "closed";
  turns: number;
  cost_credits: string;
  published: string | null;
  principal_id: string;
  updated_at: string;
}

export interface Issue {
  code: string;
  path?: string;
  message: string;
  severity?: string;
}

export interface TestResult {
  id: string;
  passed: boolean;
  failures: string[];
  path: string[];
}

export interface Finding {
  severity: "info" | "warning" | "problem";
  about: string;
  finding: string;
}

export interface SessionView extends SessionSummary {
  messages: { role: "user" | "builder"; content: string }[];
  questions: string[];
  requirements: Record<string, unknown> | null;
  draft: Record<string, unknown> | null;
  history: { turn: number; draft: Record<string, unknown> }[];
  results: {
    validation?: { ok: boolean; issues: Issue[] };
    tests?: { ok: boolean; results: TestResult[] };
    permissions?: { findings: Finding[]; explanation: string };
    repairs?: { attempt: number; role: string; outcome?: string; fixing: string[] }[];
    unresolved?: string[];
    pruned?: string[];
  };
  grants: import("./grants").Grants | null;
  grants_digest: string | null;
  budget_credits: number;
  error: { code: string; message: string } | null;
  pending: string | null; // the message a turn is working on, while it runs
}

/** 202 from a message: the turn goes on, durably; poll the session. */
export interface Pending {
  id: string;
  status: "thinking";
  status_url: string;
}

export interface Release {
  agent_id: string;
  stable_version: string;
  canary_version: string | null;
  canary_percent: number;
}

// --- runs and approvals (#169) ---------------------------------------------------------------

export interface RunSummary {
  id: string;
  agent_id: string;
  agent_version: string;
  principal_id: string;
  status: string;
  reason: string | null;
  deadline_at: string;
  created_at: string;
  finished_at: string | null;
  channel?: "rest" | "mcp" | "a2a"; // where it was started from (#191)
}

export interface PendingStep {
  instance: string;
  kind: "approval" | "wait";
  node_id: string;
  payload?: unknown;
  payload_hash?: string;
  approver_roles?: string[];
  expires_at?: string;
  deadline_at?: string;
  signal?: string;
}

export interface RunView {
  id: string;
  agent_id: string;
  agent_version: string;
  principal_id: string;
  status: string;
  reason: string | null;
  started_at: string;
  deadline_at: string;
  channel?: "rest" | "mcp" | "a2a";
  pending: PendingStep[];
  usage: { cost_credits: number; tokens: number; connector_calls: number };
  charges?: { charged: string; held: string; pending: string; at_most: string };
  error?: { code: string; message: string };
}

export interface ApprovalItem extends PendingStep {
  run_id: string;
  agent_id: string;
  agent_version: string;
  requested_by: string;
  started_at: string;
}

/** The file name in a Content-Disposition header: RFC 6266's `filename*` (UTF-8,
 *  percent-encoded), else `filename`. */
export function attachmentName(header: string | null): string {
  if (!header) return "download";
  const encoded = /filename\*\s*=\s*UTF-8''([^;]+)/i.exec(header);
  if (encoded) {
    try {
      return decodeURIComponent(encoded[1].trim());
    } catch {
      // malformed: fall through to the plain name
    }
  }
  const plain = /filename\s*=\s*"?([^";]+)"?/i.exec(header);
  return plain ? plain[1].trim() : "download";
}
