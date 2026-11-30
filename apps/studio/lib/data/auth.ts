import { api, ApiError, errorMessage } from "../api";

export interface Me {
  id: string;
  email: string;
  daily_cap_usd: string | number;
}

export const AUTH_ERRORS = {
  duplicate: "An account with this email already exists",
  badCredentials: "Email or password is incorrect",
} as const;

/** Maps an auth failure to the plain sentence shown on the form. */
export function authMessage(err: unknown): string {
  if (err instanceof ApiError) {
    if (err.status === 409) return AUTH_ERRORS.duplicate;
    if (err.status === 401) return AUTH_ERRORS.badCredentials;
  }
  return errorMessage(err, "Couldn't reach Zerolag. Try again.");
}

export const signUp = (email: string, password: string) =>
  api<{ id: string; email: string }>("/api/auth/signup", { method: "POST", body: { email, password } });

export const signIn = (email: string, password: string) =>
  api<unknown>("/api/auth/login", { method: "POST", body: { email, password } });

export const signOut = () => api<void>("/api/auth/logout", { method: "POST" });

export const me = () => api<Me>("/api/auth/me");
