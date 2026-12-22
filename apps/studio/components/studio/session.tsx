"use client";

import { createContext, useCallback, useContext, useEffect, useState } from "react";
import { ApiError, redirectToSignIn } from "@/lib/api";
import { Button } from "@/components/ui/button";
import { browserZone, me, setTimezone, zoneToSet, type Me } from "@/lib/data/auth";

const SessionContext = createContext<Me | null>(null);
const RefreshContext = createContext<() => Promise<void>>(async () => {});

/** Fetches `me` again (after joining or leaving an organisation, say). */
export function useRefreshSession(): () => Promise<void> {
  return useContext(RefreshContext);
}

/** The signed-in user. Only valid below SessionGuard. */
export function useSession(): Me {
  const user = useContext(SessionContext);
  if (!user) throw new Error("useSession used outside SessionGuard");
  return user;
}

/** The signed-in user's email, or null outside SessionGuard (a test, a sample page). */
export function useSessionEmail(): string | null {
  return useContext(SessionContext)?.email ?? null;
}

/**
 * Checks the session once. No session sends the visitor to sign-in with a
 * `next` that brings them back; children render only for a signed-in user.
 */
export function SessionGuard({ children }: { children: React.ReactNode }) {
  const [user, setUser] = useState<Me | null>(null);
  const [failed, setFailed] = useState(false);
  const [attempt, setAttempt] = useState(0);
  const refresh = useCallback(async () => {
    setUser(await me());
  }, []);
  useEffect(() => {
    let live = true;
    me()
      .then((u) => {
        if (!live) return;
        setUser(u);
        // The first Studio load sets the account's time zone from the browser (Settings changes it).
        const zone = zoneToSet(u, browserZone());
        if (zone)
          setTimezone(zone).then(
            (next) => live && setUser(next),
            () => {},
          );
      })
      .catch((err) => {
        if (!live) return;
        if (err instanceof ApiError && err.status === 401) redirectToSignIn();
        else setFailed(true);
      });
    return () => {
      live = false;
    };
  }, [attempt]);
  if (failed && !user) {
    return (
      <div className="flex min-h-screen flex-col items-center justify-center gap-4 px-6 text-center">
        <h1 className="text-xl font-semibold text-text">Can&apos;t reach Zerolag right now</h1>
        <p className="text-[15px] text-muted">Check your connection, then try again.</p>
        <Button
          onClick={() => {
            setFailed(false);
            setAttempt((n) => n + 1);
          }}
        >
          Retry
        </Button>
      </div>
    );
  }
  if (!user) return <div className="min-h-screen" aria-busy="true" />;
  return (
    <SessionContext.Provider value={user}>
      <RefreshContext.Provider value={refresh}>{children}</RefreshContext.Provider>
    </SessionContext.Provider>
  );
}
