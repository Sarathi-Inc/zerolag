"use client";

import { PageHeader } from "@/components/studio/page-header";
import { AlwaysAllowed } from "@/components/studio/approvals/always-allowed";
import { TokenRequests } from "@/components/studio/approvals/token-requests";
import { ApprovalList } from "@/components/studio/approvals/approval-list";

export default function Page() {
  return (
    <div className="flex flex-col gap-6">
      <PageHeader title="Approvals" description="Actions your agents want to take, waiting for your OK." />
      <TokenRequests />
      <ApprovalList />
      <AlwaysAllowed />
    </div>
  );
}
