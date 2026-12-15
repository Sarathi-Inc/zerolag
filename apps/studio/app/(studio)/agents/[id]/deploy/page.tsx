"use client";

import { useEffect, useState } from "react";
import { Rocket } from "lucide-react";
import { toast } from "sonner";
import {
  deployAgent, getDeployment, rollbackDeployment, updateDeployment, type Deployment,
} from "@/lib/data";
import { useAgent, useIsCollaborator, useProject, useRefreshAgent } from "@/components/studio/agent-context";
import { OwnerOnly, OWNER_ONLY_DEPLOY } from "@/components/studio/owner-only";
import { ProjectDeploy } from "@/components/studio/project-deploy";
import { DeployPanel, DeployProgress } from "@/components/studio/deploy-panel";
import { EmptyState } from "@/components/studio/empty-state";
import { Button } from "@/components/ui/button";
import { Skeleton } from "@/components/ui/skeleton";

const STEPS = ["Packaging the agent", "Publishing endpoints", "Running a health check"];
const STEP_MS = 450;

function SamplePage() {
  const { id } = useAgent();
  const refresh = useRefreshAgent();
  const [deployment, setDeployment] = useState<Deployment | null | undefined>(undefined);
  const [step, setStep] = useState<number | null>(null);

  useEffect(() => {
    let live = true;
    getDeployment(id).then((d) => live && setDeployment(d));
    return () => {
      live = false;
    };
  }, [id]);

  async function deploy() {
    for (let i = 0; i < STEPS.length; i++) {
      setStep(i);
      await new Promise((r) => setTimeout(r, STEP_MS));
    }
    setStep(STEPS.length);
    const d = await deployAgent(id);
    setDeployment(d);
    setStep(null);
    await refresh();
    toast("Your agent is live");
  }

  if (deployment === undefined) {
    return (
      <div aria-busy="true" className="flex flex-col gap-4">
        <h2 className="sr-only">Deploy</h2>
        <Skeleton className="h-[120px] rounded-card" />
        <Skeleton className="h-[96px] rounded-card" />
      </div>
    );
  }

  if (deployment === null) {
    return (
      <section aria-labelledby="dep-empty-h" className="flex flex-col gap-4">
        <h2 id="dep-empty-h" className="sr-only">Deploy</h2>
        {step !== null ? (
          <DeployProgress steps={STEPS} done={step} />
        ) : (
          <EmptyState
            icon={Rocket}
            title="Your agent isn't deployed yet"
            body="Deploy it to get an API endpoint, an MCP server and an A2A agent card."
            action={<Button onClick={() => void deploy()}>Deploy</Button>}
          />
        )}
      </section>
    );
  }

  return (
    <DeployPanel
      deployment={deployment}
      onUpdate={async () => {
        const d = await updateDeployment(id);
        if (d) setDeployment(d);
        toast(`Deployment updated to ${d?.version ?? deployment.version}`);
      }}
      onRollback={async () => {
        const d = await rollbackDeployment(id);
        if (d) setDeployment(d);
        toast(`Rolled back to ${d?.version ?? deployment.version}`);
      }}
    />
  );
}

export default function Page() {
  // a real agent deploys for real; sample agents keep their fixtures
  const project = useProject();
  const collaborator = useIsCollaborator();
  if (project && collaborator) {
    return (
      <section aria-labelledby="dep-owner-h" className="flex flex-col gap-4">
        <h2 id="dep-owner-h" className="sr-only">
          Deploy
        </h2>
        <OwnerOnly text={OWNER_ONLY_DEPLOY} />
      </section>
    );
  }
  return project ? <ProjectDeploy project={project} /> : <SamplePage />;
}
