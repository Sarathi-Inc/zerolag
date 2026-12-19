"use client";

import { useCallback, useEffect, useState } from "react";
import { CloudOff } from "lucide-react";
import { getOrganisation, type Organisation } from "@/lib/organisation";
import { useSession } from "@/components/studio/session";
import { PageHeader } from "@/components/studio/page-header";
import { EmptyState } from "@/components/studio/empty-state";
import { Button } from "@/components/ui/button";
import { Skeleton } from "@/components/ui/skeleton";
import { OrganisationView } from "./organisation-view";

/** Keyed by organisation id, so moving to another organisation starts the view's form state fresh. */
export function organisationView(org: Organisation, selfId: string, reload: () => Promise<void>) {
  return <OrganisationView key={org.id} org={org} selfId={selfId} reload={reload} />;
}

/** Organisation: its name, people and departments. Members see it read-only. */
export function OrganisationPage() {
  const me = useSession();
  const [org, setOrg] = useState<Organisation | null>(null);
  const [failed, setFailed] = useState(false);
  const reload = useCallback(async () => {
    setOrg(await getOrganisation());
  }, []);
  useEffect(() => {
    let live = true;
    getOrganisation().then(
      (o) => live && setOrg(o),
      () => live && setFailed(true),
    );
    return () => {
      live = false;
    };
  }, [me.organisation?.id]);

  return (
    <div className="mx-auto w-full max-w-[900px] pt-6 pb-16 md:pt-8">
      <PageHeader title="Organisation" description="The people you work with, and the departments they sit in." />
      <div className="mt-8">
        {failed ? (
          <EmptyState
            icon={CloudOff}
            title="Can't load your organisation"
            body="Check your connection and try again."
            action={<Button onClick={() => window.location.reload()}>Retry</Button>}
          />
        ) : !org ? (
          <Skeleton className="h-60 rounded-card" />
        ) : (
          organisationView(org, me.id, reload)
        )}
      </div>
    </div>
  );
}
