"use client";

import { useProject } from "@/components/studio/agent-context";
import { PermissionsView } from "@/components/studio/employee/role";

export default function Page() {
  const project = useProject();
  if (!project) return null;
  return <PermissionsView agentId={project.draft.id} plan={project.draft.prd?.employee} />;
}
