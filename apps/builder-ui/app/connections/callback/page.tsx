"use client";

// Where a provider sends you back after signing in to it (#216): the platform finishes
// the sign-in (only you, who started it, can), then you're back at your connections.

import { useEffect, useRef, useState } from "react";
import { callbackParams, statusText, type Connected } from "@/lib/connections";
import { AgentMark } from "@/components/AgentMark";
import { AppShell } from "@/components/AppShell";
import { ButtonLink } from "@/components/Button";
import { Panel } from "@/components/Panel";
import { Skeleton } from "@/components/Skeleton";
import { Status } from "@/components/Status";
import { Session, useSession } from "../../session";

export default function ConnectionCallback() {
  return (
    <Session>
      <AppShell>
        <Finish />
      </AppShell>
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
      <div className="centre-panel">
        <Panel>
          <h1>The connection wasn&apos;t made</h1>
          <p role="alert" className="alert">
            {problem}
          </p>
          <ButtonLink href="/connections">Back to connections</ButtonLink>
        </Panel>
      </div>
    );
  }
  if (!done)
    return (
      <div className="centre-panel">
        <Skeleton label="Finishing the connection" rows={1} />
      </div>
    );
  return (
    <div className="centre-panel">
      <Panel>
        <div className="outcome">
          <AgentMark id={done.connection.connector_id} size={48} />
          <h1>{done.connection.display_name}</h1>
          <Status tone={done.connection.status === "active" ? "ok" : "wait"}>{statusText(done.connection)}</Status>
        </div>
        <ButtonLink variant="primary" href="/connections">
          Back to connections
        </ButtonLink>
      </Panel>
    </div>
  );
}
