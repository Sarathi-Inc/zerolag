// Sign-in with Keycloak: OpenID Connect, authorization code with PKCE (ADR 0013 §7, #167).
// The same identities, tenants and roles as the API: the token Keycloak issues here is
// the one the gateway checks. The client is public (no secret in the browser).

import { UserManager, WebStorageStateStore, type User } from "oidc-client-ts";

export interface AuthSettings {
  authority: string; // the realm's issuer URL
  clientId: string;
  redirectUri: string; // where Keycloak sends the browser back: /callback
  postLogoutRedirectUri: string;
}

export function settings(origin: string, env: Record<string, string | undefined> = {}): AuthSettings {
  return {
    authority:
      env.NEXT_PUBLIC_OIDC_AUTHORITY ?? "http://127.0.0.1:8180/realms/agent-builder",
    clientId: env.NEXT_PUBLIC_OIDC_CLIENT_ID ?? "agent-builder",
    redirectUri: `${origin}/callback`,
    postLogoutRedirectUri: `${origin}/`,
  };
}

let manager: Promise<UserManager> | null = null;

/** The deployment's sign-in settings, from /runtime-config (ADR 0017, #222). */
async function runtimeSettings(): Promise<Record<string, string | undefined>> {
  try {
    const answer = await fetch("/runtime-config", { cache: "no-store" });
    if (answer.ok) {
      const c = (await answer.json()) as { authority?: string; clientId?: string };
      return { NEXT_PUBLIC_OIDC_AUTHORITY: c.authority, NEXT_PUBLIC_OIDC_CLIENT_ID: c.clientId };
    }
  } catch {
    // the build's defaults, below
  }
  return {
    NEXT_PUBLIC_OIDC_AUTHORITY: process.env.NEXT_PUBLIC_OIDC_AUTHORITY,
    NEXT_PUBLIC_OIDC_CLIENT_ID: process.env.NEXT_PUBLIC_OIDC_CLIENT_ID,
  };
}

/** The one UserManager for this tab. Browser only. */
export function userManager(): Promise<UserManager> {
  if (!manager) manager = runtimeSettings().then(create);
  return manager;
}

function create(env: Record<string, string | undefined>): UserManager {
  const s = settings(window.location.origin, env);
  return new UserManager({
    authority: s.authority,
    client_id: s.clientId,
    redirect_uri: s.redirectUri,
    post_logout_redirect_uri: s.postLogoutRedirectUri,
    response_type: "code", // with PKCE, which oidc-client-ts always adds
    scope: "openid profile email organization",
    // The session lasts as long as the tab: nothing is left in the browser after it.
    userStore: new WebStorageStateStore({ store: window.sessionStorage }),
    automaticSilentRenew: true,
  });
}

export async function currentUser(): Promise<User | null> {
  const user = await (await userManager()).getUser();
  return user && !user.expired ? user : null;
}

export async function signIn(returnTo = "/"): Promise<void> {
  await (await userManager()).signinRedirect({ state: { returnTo } });
}

export async function signOut(): Promise<void> {
  await (await userManager()).signoutRedirect();
}

/** Finishes the redirect from Keycloak; returns where the user was going. */
export async function completeSignIn(): Promise<string> {
  const user = await (await userManager()).signinRedirectCallback();
  const state = user.state as { returnTo?: string } | undefined;
  return safeReturn(state?.returnTo);
}

/** Only a path on this site: a sign-in never sends anyone elsewhere. */
export function safeReturn(returnTo: string | undefined): string {
  return returnTo && returnTo.startsWith("/") && !returnTo.startsWith("//") ? returnTo : "/";
}
