"use client";

// Where Keycloak sends the browser back after sign-in: finish the code exchange (PKCE),
// then go where the user was going.

import { useEffect, useState } from "react";
import { completeSignIn } from "@/lib/auth";
import { AgentMark } from "@/components/AgentMark";
import { ButtonLink } from "@/components/Button";

export default function Callback() {
  const [problem, setProblem] = useState<string | null>(null);

  useEffect(() => {
    completeSignIn()
      .then((returnTo) => window.location.replace(returnTo))
      .catch((err) => setProblem(err instanceof Error ? err.message : String(err)));
  }, []);

  return (
    <main className="centred" aria-busy={problem ? undefined : "true"}>
      <AgentMark id="agent-builder" size={48} />
      {problem ? (
        <div className="sheet centred-sheet">
          <h1>Sign-in didn&apos;t finish</h1>
          <p role="alert" className="alert">
            {problem}
          </p>
          <ButtonLink variant="primary" href="/">
            Try again
          </ButtonLink>
        </div>
      ) : (
        <p className="centred-line">Finishing sign-in…</p>
      )}
    </main>
  );
}
