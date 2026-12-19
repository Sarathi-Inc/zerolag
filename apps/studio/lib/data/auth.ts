import { api, ApiError, errorMessage } from "../api";

export interface Me {
  id: string;
  email: string;
  daily_cap_usd: string | number;
  /** the account's IANA time zone (AI employees' schedules); null until set */
  timezone?: string | null;
  is_admin?: boolean;
  is_founding_admin?: boolean;
  /** the monthly spending limit; null means no monthly limit */
  monthly_cap_usd?: string | null;
  /** the model gateway's public address, for Settings and its code snippets */
  gateway_url?: string;
  /** the organisation this person is in, with their role there */
  organisation?: { id: string; name: string; role: "admin" | "member" } | null;
  /** invites waiting for an answer */
  pending_invites?: PendingInvite[];
}

export interface PendingInvite {
  id: string;
  organisation_name: string;
  /** null when the inviter's account is gone */
  invited_by_email: string | null;
  role: "admin" | "member";
  expires_at: string;
}

export const AUTH_ERRORS = {
  duplicate: "An account with this email already exists",
  inviteOnly: "Sign-up is by invitation only.",
  badCredentials: "Email or password is incorrect",
} as const;

/** Maps an auth failure to the plain sentence shown on the form. */
export function authMessage(err: unknown): string {
  if (err instanceof ApiError) {
    if (err.status === 409) return AUTH_ERRORS.duplicate;
    // the API's own sentence: "Sign-up is by invitation only." or "This account is disabled. Contact …"
    if (err.status === 403)
      return err.fromApi && err.detail ? err.detail : AUTH_ERRORS.inviteOnly;
    if (err.status === 401) return AUTH_ERRORS.badCredentials;
  }
  return errorMessage(err, "Couldn't reach Zerolag. Try again.");
}

export const signUp = (email: string, password: string) =>
  api<{ id: string; email: string }>("/api/auth/signup", {
    method: "POST",
    body: { email, password },
  });

export const signIn = (email: string, password: string) =>
  api<unknown>("/api/auth/login", {
    method: "POST",
    body: { email, password },
  });

export const signOut = () => api<void>("/api/auth/logout", { method: "POST" });

export const me = () => api<Me>("/api/auth/me");

/** Sets the account-wide time zone (an IANA name such as "Asia/Kolkata"). */
export const setTimezone = (timezone: string) =>
  api<Me>("/api/auth/me", { method: "PATCH", body: { timezone } });

/** This browser's IANA time zone, or null when it can't tell. */
export function browserZone(): string | null {
  try {
    return Intl.DateTimeFormat().resolvedOptions().timeZone || null;
  } catch {
    return null;
  }
}

/** The zone to set on the first Studio load: the browser's, only while the account has none. */
export function zoneToSet(
  user: Pick<Me, "timezone">,
  browser: string | null,
): string | null {
  return !user.timezone && browser ? browser : null;
}

/** The zones to pick from in Settings, with the current one first if the list lacks it. */
export function zoneChoices(current: string | null | undefined): string[] {
  let all: string[] = [];
  try {
    all = Intl.supportedValuesOf("timeZone");
  } catch {
    all = [];
  }
  if (!all.includes("UTC")) all = ["UTC", ...all];
  return current && !all.includes(current) ? [current, ...all] : all;
}
