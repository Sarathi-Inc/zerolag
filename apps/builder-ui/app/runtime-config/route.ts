// The sign-in settings, from the deployment at runtime (ADR 0017, #222): which OIDC issuer
// and client the browser signs in with. Not secrets: a public client, as the issuer
// itself publishes. NEXT_PUBLIC_* build-time values remain the defaults.

export const dynamic = "force-dynamic";

export function GET() {
  return Response.json(
    {
      authority:
        process.env.OIDC_AUTHORITY ??
        process.env.NEXT_PUBLIC_OIDC_AUTHORITY ??
        "http://127.0.0.1:8180/realms/agent-builder",
      clientId: process.env.OIDC_CLIENT_ID ?? process.env.NEXT_PUBLIC_OIDC_CLIENT_ID ?? "agent-builder",
    },
    { headers: { "Cache-Control": "no-store" } },
  );
}
