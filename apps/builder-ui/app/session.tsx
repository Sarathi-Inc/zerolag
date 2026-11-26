"use client";

// Who is signed in, for every page: the Keycloak user and the gateway's view of them.
// A page inside <Session> renders only once the user is known; anyone signed out is
// sent to Keycloak, and comes back to the page they asked for.

import { createContext, useContext, useEffect, useMemo, useState, type ReactNode } from "react";
import type { User } from "oidc-client-ts";
import { client, type WhoAmI } from "@/lib/api";
import { currentUser, signIn, signOut } from "@/lib/auth";
import { AgentMark } from "@/components/AgentMark";
import { Button } from "@/components/Button";

interface SessionValue {
  user: User;
  me: WhoAmI;
  api: ReturnType<typeof client>;
  signOut: () => Promise<void>;
}

const SessionContext = createContext<SessionValue | null>(null);

export function useSession(): SessionValue {
  const value = useContext(SessionContext);
  if (!value) throw new Error("useSession is used outside <Session>");
  return value;
}

export function Session({ children }: { children: ReactNode }) {
  const [user, setUser] = useState<User | null>(null);
  const [me, setMe] = useState<WhoAmI | null>(null);
  const [problem, setProblem] = useState<string | null>(null);
  const api = useMemo(() => client(async () => (await currentUser())?.access_token ?? null), []);

  useEffect(() => {
    let cancelled = false;
    (async () => {
      const signedIn = await currentUser();
      if (!signedIn) {
        await signIn(window.location.pathname + window.location.search);
        return;
      }
      try {
        const who = await api.get<WhoAmI>("/v1/whoami");
        if (!cancelled) {
          setUser(signedIn);
          setMe(who);
        }
      } catch (err) {
        if (!cancelled) setProblem(err instanceof Error ? err.message : String(err));
      }
    })();
    return () => {
      cancelled = true;
    };
  }, [api]);

  if (problem) {
    return (
      <main className="centred">
        <div className="sheet centred-sheet">
          <AgentMark id="agent-builder" size={48} />
          <h1>Can&apos;t reach the platform</h1>
          <p role="alert" className="alert">
            {problem}
          </p>
          <Button onClick={() => signOut()}>Sign out</Button>
        </div>
      </main>
    );
  }
  if (!user || !me) {
    return (
      <main className="centred" aria-busy="true">
        <AgentMark id="agent-builder" size={48} />
        <p className="centred-line">Signing you in…</p>
      </main>
    );
  }
  return (
    <SessionContext.Provider value={{ user, me, api, signOut }}>{children}</SessionContext.Provider>
  );
}
