"use client";

// Where Keycloak sends the browser back after sign-in: finish the code exchange (PKCE),
// then go where the user was going.

import { useEffect, useState } from "react";
import { completeSignIn } from "@/lib/auth";

export default function Callback() {
  const [problem, setProblem] = useState<string | null>(null);

  useEffect(() => {
    completeSignIn()
      .then((returnTo) => window.location.replace(returnTo))
      .catch((err) => setProblem(err instanceof Error ? err.message : String(err)));
  }, []);

  return (
    <main className="centred">
      {problem ? (
        <>
          <h1>Sign-in didn&apos;t finish</h1>
          <p>{problem}</p>
          <a href="/">Try again</a>
        </>
      ) : (
        <p>Finishing sign-in…</p>
      )}
    </main>
  );
}
