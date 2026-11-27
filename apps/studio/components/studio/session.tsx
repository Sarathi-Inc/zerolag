"use client";

import { createContext, useContext, useEffect, useState } from "react";
import { redirectToSignIn } from "@/lib/api";
import { me, type Me } from "@/lib/data/auth";

const SessionContext = createContext<Me | null>(null);

/** The signed-in user. Only valid below SessionGuard. */
export function useSession(): Me {
  const user = useContext(SessionContext);
  if (!user) throw new Error("useSession used outside SessionGuard");
  return user;
}

/**
 * Checks the session once. No session sends the visitor to sign-in with a
 * `next` that brings them back; children render only for a signed-in user.
 */
export function SessionGuard({ children }: { children: React.ReactNode }) {
  const [user, setUser] = useState<Me | null>(null);
  useEffect(() => {
    let live = true;
    me()
      .then((u) => live && setUser(u))
      .catch(() => {
        if (live) redirectToSignIn();
      });
    return () => {
      live = false;
    };
  }, []);
  if (!user) return <div className="min-h-screen" aria-busy="true" />;
  return <SessionContext.Provider value={user}>{children}</SessionContext.Provider>;
}
