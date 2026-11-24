"use client";

import { useSession } from "./session";

export function Header() {
  const { user, me, signOut } = useSession();
  const name = user.profile.name ?? user.profile.preferred_username ?? me.principal_id;
  return (
    <header className="bar">
      <a href="/" className="brand">
        Agent Builder
      </a>
      <nav>
        <a href="/">Agents</a>
        <a href="/builder">Build</a>
        <a href="/runs">Runs</a>
        <a href="/approvals">Approvals</a>
        <a href="/connections">Connections</a>
        <a href="/knowledge">Knowledge</a>
        <a href="/memories">Memory</a>
      </nav>
      <span className="who">
        {name} · <span title="Your roles in this tenant">{me.roles.join(", ") || "no roles"}</span>
      </span>
      <button onClick={() => signOut()}>Sign out</button>
    </header>
  );
}

export function canBuild(roles: string[]): boolean {
  return roles.includes("owner") || roles.includes("publisher");
}
