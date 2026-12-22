"use client";

import { useState } from "react";
import { toast } from "sonner";
import { errorMessage } from "@/lib/api";
import { LEAVE_CONFIRM, leaveAndRefresh, type Organisation } from "@/lib/organisation";
import { Button } from "@/components/ui/button";
import { ConfirmDialog } from "@/components/studio/confirm-dialog";
import { useRefreshSession } from "@/components/studio/session";
import { NameSection } from "./name-section";
import { PeopleSection } from "./people-section";
import { DepartmentsSection } from "./departments-section";
import { BudgetSection } from "./budget-section";
import { FormerMembersSection } from "./former-members-section";

/** Runs a change, shows the API's sentence when it fails, and reloads the organisation when it works. */
export function useAct(reload: () => Promise<void>) {
  const [busy, setBusy] = useState(false);
  async function act(fn: () => Promise<unknown>): Promise<boolean> {
    if (busy) return false;
    setBusy(true);
    try {
      await fn();
      await reload();
      return true;
    } catch (e) {
      toast(errorMessage(e));
      return false;
    } finally {
      setBusy(false);
    }
  }
  return { busy, act };
}

export function OrganisationView({ org, selfId, reload }: { org: Organisation; selfId: string; reload: () => Promise<void> }) {
  const isAdmin = org.role === "admin";
  const refreshMe = useRefreshSession();
  const [leaving, setLeaving] = useState(false);
  return (
    <div className="flex flex-col gap-10">
      <NameSection org={org} isAdmin={isAdmin} reload={reload} />
      {isAdmin && org.budget ? <BudgetSection budget={org.budget} /> : null}
      <PeopleSection org={org} selfId={selfId} isAdmin={isAdmin} reload={reload} />
      <DepartmentsSection org={org} isAdmin={isAdmin} reload={reload} />
      {isAdmin ? <FormerMembersSection org={org} reload={reload} /> : null}
      {org.members.length > 1 && (
        <div>
          <Button variant="secondary" onClick={() => setLeaving(true)}>
            Leave organisation
          </Button>
        </div>
      )}
      <ConfirmDialog
        open={leaving}
        onOpenChange={setLeaving}
        title="Leave organisation?"
        description={LEAVE_CONFIRM}
        confirmLabel="Leave organisation"
        destructive
        onConfirm={async () => {
          try {
            if (!(await leaveAndRefresh(refreshMe))) window.location.reload();
          } catch (e) {
            toast(errorMessage(e));
          }
        }}
      />
    </div>
  );
}
