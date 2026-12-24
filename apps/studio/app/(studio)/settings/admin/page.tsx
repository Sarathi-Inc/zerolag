"use client";

import { useEffect, useState, type ReactNode } from "react";
import Link from "next/link";
import { ArrowLeft, CloudOff } from "lucide-react";
import { errorMessage } from "@/lib/api";
import { listInvites, listUsers, type AdminInvite, type AdminOrganisation, type AdminUser } from "@/lib/data";
import { PageHeader } from "@/components/studio/page-header";
import { EmptyState } from "@/components/studio/empty-state";
import { useSession } from "@/components/studio/session";
import { InvitesSection } from "@/components/studio/admin/invites-section";
import { AgentMovesSection } from "@/components/studio/admin/agent-moves";
import { UsersSection } from "@/components/studio/admin/users-section";
import { OrganisationsLoadError, OrganisationsSection, loadOrganisations } from "@/components/studio/admin/organisations-section";
import { Button } from "@/components/ui/button";
import { Skeleton } from "@/components/ui/skeleton";

function Card({ id, title, description, children }: { id: string; title: string; description: string; children: ReactNode }) {
  return (
    <section aria-labelledby={id} className="rounded-card border border-border bg-surface p-5">
      <h2 id={id} className="text-xl font-semibold text-text">
        {title}
      </h2>
      <p className="mt-1 text-[13px] text-muted">{description}</p>
      <div className="mt-4">{children}</div>
    </section>
  );
}

export default function Page() {
  const me = useSession();
  const [invites, setInvites] = useState<AdminInvite[] | null>(null);
  const [users, setUsers] = useState<AdminUser[] | null>(null);
  const [orgs, setOrgs] = useState<AdminOrganisation[] | null>(null);
  const [orgsFailed, setOrgsFailed] = useState<string | null>(null);
  const [failed, setFailed] = useState<string | null>(null);
  const [attempt, setAttempt] = useState(0);
  const [orgsAttempt, setOrgsAttempt] = useState(0);

  useEffect(() => {
    if (!me.is_admin) return;
    let live = true;
    Promise.all([listInvites(), listUsers()]).then(
      ([i, u]) => {
        if (!live) return;
        setInvites(i);
        setUsers(u);
      },
      (e) => live && setFailed(errorMessage(e, "Check your connection and try again.")),
    );
    return () => {
      live = false;
    };
  }, [me.is_admin, attempt]);

  // Organisations load on their own: if they fail, only their card says so.
  useEffect(() => {
    if (!me.is_admin) return;
    let live = true;
    void loadOrganisations().then((r) => {
      if (!live) return;
      if ("error" in r) setOrgsFailed(r.error);
      else setOrgs(r.organisations);
    });
    return () => {
      live = false;
    };
  }, [me.is_admin, attempt, orgsAttempt]);

  return (
    <div className="mx-auto w-full max-w-[860px] pt-6 md:pt-8">
      <Link href="/settings" className="mb-3 inline-flex items-center gap-1 text-[13px] text-muted hover:text-text">
        <ArrowLeft className="size-3.5" aria-hidden="true" /> Settings
      </Link>
      <PageHeader title="Admin" description="Who can sign up to Zerolag, who is an admin, and how much each account and organisation can spend." />
      {!me.is_admin ? (
        <p className="mt-6 text-[15px] text-muted">Only admins can see this page.</p>
      ) : failed ? (
        <div className="mt-6">
          <EmptyState
            icon={CloudOff}
            title="Can't load the admin page"
            body={failed}
            action={
              <Button
                onClick={() => {
                  setFailed(null);
                  setAttempt((n) => n + 1);
                }}
              >
                Retry
              </Button>
            }
          />
        </div>
      ) : (
        <div className="mt-6 flex flex-col gap-6">
          <Card id="invites-h" title="Invites" description="Only invited emails can create an account.">
            {invites ? <InvitesSection invites={invites} onChange={setInvites} /> : <Skeleton className="h-28 rounded-card" />}
          </Card>
          <Card
            id="users-h"
            title="Users"
            description={
              me.is_founding_admin
                ? "Admins can invite people and disable accounts. Only founding admins set spending limits."
                : "Admins can invite people and disable accounts. Spending limits are set by founding admins."
            }
          >
            {users ? (
              <UsersSection users={users} isFounder={!!me.is_founding_admin} meId={me.id} onChange={setUsers} />
            ) : (
              <Skeleton className="h-40 rounded-card" />
            )}
          </Card>
          <Card
            id="orgs-h"
            title="Organisations"
            description={
              me.is_founding_admin
                ? "Each organisation's spend, with optional daily and monthly totals for everyone in it together. Only founding admins set totals."
                : "Each organisation's spend, with optional daily and monthly totals for everyone in it together. Totals are set by founding admins."
            }
          >
            {orgsFailed ? (
              <OrganisationsLoadError
                message={orgsFailed}
                onRetry={() => {
                  setOrgsFailed(null);
                  setOrgsAttempt((n) => n + 1);
                }}
              />
            ) : orgs ? (
              <OrganisationsSection organisations={orgs} isFounder={!!me.is_founding_admin} onChange={setOrgs} />
            ) : (
              <Skeleton className="h-40 rounded-card" />
            )}
          </Card>
          <Card
            id="moves-h"
            title="Move agents into Zerolag"
            description="Bring agents that still run in their own containers inside Zerolag."
          >
            <AgentMovesSection />
          </Card>
        </div>
      )}
    </div>
  );
}
