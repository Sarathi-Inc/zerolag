"use client";

import { useState } from "react";
import { toast } from "sonner";
import { errorMessage } from "@/lib/api";
import type { PendingInvite } from "@/lib/data/auth";
import { INVITE_PRIVACY, inviteLine, joinInvite, turnDownInvite } from "@/lib/organisation";
import { Button } from "@/components/ui/button";
import { useRefreshSession } from "@/components/studio/session";

/** One notice per invite waiting for an answer. */
export function InviteNotices({ invites }: { invites: PendingInvite[] }) {
  if (invites.length === 0) return null;
  return (
    <div className="mb-8 flex flex-col gap-3">
      {invites.map((i) => (
        <InviteNotice key={i.id} invite={i} />
      ))}
    </div>
  );
}

function InviteNotice({ invite }: { invite: PendingInvite }) {
  const refresh = useRefreshSession();
  const [busy, setBusy] = useState(false);
  async function run(act: (id: string, refresh: () => Promise<void>) => Promise<boolean>) {
    if (busy) return;
    setBusy(true);
    try {
      // The change went through; if only the refresh failed, reload rather than report a failure.
      if (!(await act(invite.id, refresh))) window.location.reload();
    } catch (e) {
      toast(errorMessage(e));
      setBusy(false);
    }
  }
  return (
    <section aria-label="Organisation invite" className="rounded-card border border-border bg-surface px-5 py-4">
      <p className="text-[15px] font-medium text-text">{inviteLine(invite.invited_by_email, invite.organisation_name)}</p>
      <div className="mt-3 flex gap-2">
        <Button disabled={busy} onClick={() => void run(joinInvite)}>
          Join
        </Button>
        <Button variant="secondary" disabled={busy} onClick={() => void run(turnDownInvite)}>
          Decline
        </Button>
      </div>
      <p className="mt-3 text-[13px] text-muted">{INVITE_PRIVACY}</p>
    </section>
  );
}
