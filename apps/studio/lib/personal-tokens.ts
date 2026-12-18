import { api } from "./api";
import { whenWords } from "./employees";

/** Typed client for /api/personal-tokens: the owner's own AI tools reach Zerolag with these. */

/** Mirrors the server's PERMISSIONS (`outside/permissions.py`), in its order. */
export type Permission = "read" | "read:sensitive" | "build" | "use" | "approve" | "delegate" | "deploy" | "admin";

/** The permissions this release offers, with the words the form and the rows use. */
export const OFFERED_PERMISSIONS: { value: Permission; label: string; description: string }[] = [
  { value: "read", label: "Read", description: "Read — see agents, plans, versions, tests, activity, approvals and usage." },
  {
    value: "read:sensitive",
    label: "Read details",
    description: "Read details — also allowed actions and custom app addresses. Never secret values.",
  },
  {
    value: "build",
    label: "Build",
    description:
      "Build — start agents, talk to their builder, approve plans, run tests and improvements. Risky and live changes wait for you.",
  },
  {
    value: "use",
    label: "Use",
    description:
      "Use — give AI employees tasks and call your deployed agents. Agent calls count against your daily cap, not the token's.",
  },
  {
    value: "approve",
    label: "Approve in your app",
    description:
      "Approve in your app — answer this AI employee's approvals from the app that started the task. Paying, deleting and new kinds of actions still come here.",
  },
  {
    value: "delegate",
    label: "Delegate",
    description: "Delegate — ask Delegate. It can act across your account; actions still wait for your approval.",
  },
  { value: "deploy", label: "Deploy", description: "Deploy — deploy, take offline, pause and resume. Deploying waits for you." },
  { value: "admin", label: "Admin", description: "Admin — ask to connect apps and change autonomy. Connections always wait for you." },
];

export const APPROVE_NEEDS_USE = "Approve in your app needs Use.";

export interface PersonalToken {
  id: string;
  name: string;
  permissions: Permission[];
  all_agents: boolean;
  /** Project ids: agents and AI employees are both projects */
  project_ids: string[];
  /** dollars a day, as the API sends it ("10.00") */
  daily_cap_usd: string;
  confirm_risky: boolean;
  created_at: string | null;
  expires_at: string | null;
  last_used_at: string | null;
  /** a use token made on another token's request: that token's name */
  requested_by?: string | null;
}
export interface PersonalTokenPage {
  tokens: PersonalToken[];
  /** the API's public address, for the Claude Code config */
  base_url: string;
}
export interface NewPersonalToken {
  name: string;
  permissions: Permission[];
  all_agents: boolean;
  project_ids: string[];
  daily_cap_usd: string;
  confirm_risky: boolean;
  expires_in_days?: 30 | 90;
  expires_at?: string;
}
export interface TokenEvent {
  call: string;
  agent: string | null;
  outcome: string;
  /** Who decided an approval in the token's app, or a minute's agent calls ("30 calls"). */
  detail?: string | null;
  at: string | null;
}
export interface TokenEventPage {
  events: TokenEvent[];
  next_cursor: string | null;
}

const P = "/api/personal-tokens";

export const listPersonalTokens = () => api<PersonalTokenPage>(P);
export const createPersonalToken = (body: NewPersonalToken) =>
  api<{ token: PersonalToken; plaintext: string }>(P, { method: "POST", body });
export const listTokenEvents = (id: string, cursor?: string | null) =>
  api<TokenEventPage>(`${P}/${encodeURIComponent(id)}/events${cursor ? `?cursor=${encodeURIComponent(cursor)}` : ""}`);
export const revokePersonalToken = (id: string) => api<void>(`${P}/${encodeURIComponent(id)}`, { method: "DELETE" });

export const REVOKE_TOKEN_CONFIRM =
  "Revoke this token? Your tools stop reaching Zerolag with it at once, and its tasks still waiting to start are cancelled. Tasks already running carry on.";
export const TOKEN_SHOWN_ONCE = "Copy it now: it won't be shown again.";
export const NAME_MAX = 60;

/** The Claude Code config. It never holds a real token: the token is in the once-only box. */
export function claudeCodeConfig(baseUrl: string): string {
  return JSON.stringify(
    {
      mcpServers: {
        zerolag: { type: "http", url: `${baseUrl.replace(/\/+$/, "")}/mcp`, headers: { Authorization: "Bearer <your token>" } },
      },
    },
    null,
    2,
  );
}

/** The second snippet: a first call to check the token works. It never holds a real token. */
export function curlExample(baseUrl: string): string {
  return `curl -H "Authorization: Bearer <your token>" ${baseUrl.replace(/\/+$/, "")}/v1/me`;
}

/** What a token reaches, in words: every agent, or the chosen ones by name. */
export function reachWords(t: Pick<PersonalToken, "all_agents" | "project_ids">, names: Record<string, string>): string {
  if (t.all_agents) return "All agents";
  const named = t.project_ids.map((id) => names[id] ?? "An agent");
  return named.length ? named.join(", ") : "No agents";
}

/** The permissions in words, in the order they are offered: "Read, Use". */
export function permissionWords(perms: string[]): string {
  const label = (p: string) => OFFERED_PERMISSIONS.find((o) => o.value === p)?.label ?? p;
  const order = OFFERED_PERMISSIONS.map((o) => o.value as string);
  const known = order.filter((p) => perms.includes(p));
  const other = perms.filter((p) => !order.includes(p));
  return [...known, ...other].map(label).join(", ") || "No permissions";
}

/** "$10.00 a day" from the API's amount. */
export const capWords = (usd: string) => `$${Number(usd).toFixed(2)} a day`;

/** Every permission but Delegate works on agents, so needs a reach; Delegate alone does not. */
export const needsReach = (perms: string[]) => perms.some((p) => p !== "delegate");
/** Approve in your app answers the approvals of tasks the token gave, so it comes with Use. */
export const approveWithoutUse = (perms: string[]) => perms.includes("approve") && !perms.includes("use");
export const RISKY_OFF_WARNING = "Deploying, risky plans and changes to live AI employees will happen without asking you.";

export const isExpired = (iso: string | null, now: Date = new Date()) => !!iso && new Date(iso).getTime() <= now.getTime();

/** "Expired" once the date has passed (the server refuses it), else when it expires. */
export const expiryWords = (iso: string | null, now: Date = new Date()) =>
  !iso ? "" : isExpired(iso, now) ? "Expired" : `Expires ${whenWords(iso)}`;

/** Live tokens first, expired ones after; each group keeps the server's order. */
export function sortTokens<T extends Pick<PersonalToken, "expires_at">>(tokens: T[], now: Date = new Date()): T[] {
  return [...tokens.filter((t) => !isExpired(t.expires_at, now)), ...tokens.filter((t) => isExpired(t.expires_at, now))];
}

/** The smallest daily cap a token may have (the server's MIN_CAP). */
export const MIN_CAP = 0.5;
/** The cap the form starts with: $10, or the owner's own daily cap when that is lower. */
export function defaultCap(ownerCap: number | null | undefined): string {
  const cap = ownerCap != null && Number.isFinite(ownerCap) && ownerCap > 0 ? Math.min(10, ownerCap) : 10;
  return cap.toFixed(2);
}

/** The create form is ready with a name, a permission, reach when the permission needs it
 *  (all agents or some), a cap from $0.50 (as it is sent, to the cent) up to the owner's own
 *  daily cap when known and, for "On a date", a date. */
export function canCreate(f: {
  name: string;
  permissions: Permission[];
  all: boolean;
  chosen: string[];
  cap: string;
  expiry: "30" | "90" | "date";
  date: string;
  /** the owner's own daily cap, when known */
  ownerCap?: number | null;
}): boolean {
  const cap = Number(Number(f.cap).toFixed(2)); // as it is sent
  return (
    !!f.name.trim() &&
    f.permissions.length > 0 &&
    !approveWithoutUse(f.permissions) &&
    (!needsReach(f.permissions) || f.all || f.chosen.length > 0) &&
    f.cap.trim() !== "" &&
    Number.isFinite(cap) &&
    cap >= MIN_CAP &&
    (f.ownerCap == null || cap <= f.ownerCap) &&
    (f.expiry !== "date" || !!f.date)
  );
}

/** The create form's expiry choice as the API's fields: a date becomes the end of that day (UTC). */
export function expiryFields(choice: "30" | "90" | "date", date: string): Pick<NewPersonalToken, "expires_in_days" | "expires_at"> {
  if (choice === "30") return { expires_in_days: 30 };
  if (choice === "90") return { expires_in_days: 90 };
  return { expires_at: `${date}T23:59:59Z` };
}

/** The earliest and latest date a token can expire on (YYYY-MM-DD): tomorrow to today + 364 days,
 *  so the end of the chosen day is always inside the server's one-year cap. */
export function dateBounds(now: Date = new Date()): { min: string; max: string } {
  const day = (n: number) => new Date(Date.UTC(now.getUTCFullYear(), now.getUTCMonth(), now.getUTCDate() + n)).toISOString().slice(0, 10);
  return { min: day(1), max: day(364) };
}

/** The create form's fields as the API's body. */
export function tokenBody(f: {
  name: string;
  permissions: Permission[];
  all: boolean;
  chosen: string[];
  cap: string;
  expiry: "30" | "90" | "date";
  date: string;
  confirmRisky: boolean;
}): NewPersonalToken {
  const reach = needsReach(f.permissions);
  return {
    name: f.name.trim(),
    permissions: f.permissions,
    all_agents: reach && f.all,
    project_ids: reach && !f.all ? f.chosen : [],
    daily_cap_usd: Number(f.cap).toFixed(2),
    confirm_risky: f.confirmRisky,
    ...expiryFields(f.expiry, f.date),
  };
}
