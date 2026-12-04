"use client";

import { useEffect, useState } from "react";
import { getIdentity } from "@/lib/assistant";
import { Permissions } from "@/components/studio/approvals/permissions";

/** The Assistant's "Always allowed" list, or nothing before the Assistant has an identity. */
export function AssistantPermissionsView({ agentId }: { agentId: string | null }) {
  return agentId ? <Permissions agentId={agentId} /> : null;
}

/** What the Assistant may always do without asking (granted on approval cards), each revocable. */
export function AssistantPermissions() {
  const [agentId, setAgentId] = useState<string | null>(null);
  useEffect(() => {
    let live = true;
    getIdentity().then(
      (id) => live && setAgentId(id),
      () => {},
    );
    return () => {
      live = false;
    };
  }, []);
  return <AssistantPermissionsView agentId={agentId} />;
}
