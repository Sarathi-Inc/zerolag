"use client";

import { useAgent, useProject } from "@/components/studio/agent-context";
import { RoleView } from "@/components/studio/employee/role";

export default function Page() {
  const agent = useAgent();
  const project = useProject();
  return <RoleView name={agent.name} plan={project?.draft.prd?.employee} />;
}
