import { api } from "./api";
import { whenWords } from "./employees";

/** Typed client for /api/personal-tokens: the owner's own AI tools reach Zerolag with these. */

export interface PersonalToken {
  id: string;
  name: string;
  all_employees: boolean;
  /** Employee ids (not agent ids) */
  employee_ids: string[];
  delegate: boolean;
  created_at: string | null;
  expires_at: string | null;
  last_used_at: string | null;
}
export interface PersonalTokenPage {
  tokens: PersonalToken[];
  /** the API's public address, for the Claude Code config */
  base_url: string;
}
export interface NewPersonalToken {
  name: string;
  all_employees: boolean;
  employee_ids: string[];
  delegate: boolean;
  expires_in_days?: 30 | 90;
  expires_at?: string;
}

const P = "/api/personal-tokens";

export const listPersonalTokens = () => api<PersonalTokenPage>(P);
export const createPersonalToken = (body: NewPersonalToken) =>
  api<{ token: PersonalToken; plaintext: string }>(P, { method: "POST", body });
export const revokePersonalToken = (id: string) => api<void>(`${P}/${encodeURIComponent(id)}`, { method: "DELETE" });

export const REVOKE_TOKEN_CONFIRM =
  "Revoke this token? Your tools stop reaching Zerolag with it at once, and its tasks still waiting to start are cancelled. Tasks already running carry on.";
export const DELEGATE_WARNING = "Anything you could ask Delegate, this token can ask. Actions still wait for your approval.";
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

/** What a token reaches, in words: every AI employee, or the chosen ones by name. */
export function reachWords(t: Pick<PersonalToken, "all_employees" | "employee_ids">, names: Record<string, string>): string {
  if (t.all_employees) return "All AI employees";
  const named = t.employee_ids.map((id) => names[id] ?? "An AI employee");
  return named.length ? named.join(", ") : "No AI employees";
}

export const isExpired = (iso: string | null, now: Date = new Date()) => !!iso && new Date(iso).getTime() <= now.getTime();

/** "Expired" once the date has passed (the server refuses it), else when it expires. */
export const expiryWords = (iso: string | null, now: Date = new Date()) =>
  !iso ? "" : isExpired(iso, now) ? "Expired" : `Expires ${whenWords(iso)}`;

/** Live tokens first, expired ones after; each group keeps the server's order. */
export function sortTokens<T extends Pick<PersonalToken, "expires_at">>(tokens: T[], now: Date = new Date()): T[] {
  return [...tokens.filter((t) => !isExpired(t.expires_at, now)), ...tokens.filter((t) => isExpired(t.expires_at, now))];
}

/** The create form is ready with a name, something to reach (all, some employees, or only
 *  Delegate) and, for "On a date", a date. */
export function canCreate(f: { name: string; all: boolean; chosen: string[]; delegate: boolean; expiry: "30" | "90" | "date"; date: string }): boolean {
  return !!f.name.trim() && (f.all || f.chosen.length > 0 || f.delegate) && (f.expiry !== "date" || !!f.date);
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
