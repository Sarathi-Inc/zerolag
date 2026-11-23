"use client";

// Where a provider sends you back after signing in to it (#216): the platform finishes
// the sign-in (only you, who started it, can), then you're back at your connections.

import { useEffect, useRef, useState } from "react";
import { callbackParams, statusText, type Connected } from "@/lib/connections";
import { Header } from "../../header";
import { Session, useSession } from "../../session";

export default function ConnectionCallback() {
  return (
    <Session>
      <Header />
      <main className="page">
        <Finish />
      </main>
    </Session>
  );
}

function Finish() {
  const { api } = useSession();
  const [done, setDone] = useState<Connected | null>(null);
  const [problem, setProblem] = useState<string | null>(null);
  const sent = useRef(false); // a code works once: never post it twice

  useEffect(() => {
    if (sent.current) return;
    sent.current = true;
    const answer = callbackParams(window.location.search);
    window.history.replaceState(null, "", "/connections/callback"); // the code leaves the URL
    if ("error" in answer) {
      setProblem(answer.error ?? "The sign-in didn't finish.");
      return;
    }
    api
      .post<Connected>("/v1/connections/callback", answer)
      .then(setDone)
      .catch((err) => setProblem(err instanceof Error ? err.message : String(err)));
  }, [api]);

  if (problem) {
    return (
      <section>
        <h1>The connection wasn&apos;t made</h1>
        <p role="alert">{problem}</p>
        <a href="/connections">Back to connections</a>
      </section>
    );
  }
  if (!done) return <p aria-busy="true">Finishing the connection…</p>;
  return (
    <section>
      <h1>{done.connection.display_name}</h1>
      <p>
        <span className="badge ok">{statusText(done.connection)}</span>
      </p>
      <a href="/connections">Back to connections</a>
    </section>
  );
}
