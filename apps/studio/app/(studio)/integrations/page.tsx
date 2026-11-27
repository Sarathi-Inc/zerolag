"use client";

import { PageHeader } from "@/components/studio/page-header";
import { LaterLevel } from "@/components/studio/later-level";

export default function Page() {
  return (
    <div className="mx-auto w-full max-w-[1100px] pt-6 md:pt-8">
      <PageHeader title="Integrations" description="Connections to apps like Gmail and Slack. Not available in Level 1." />
      <div className="mt-6">
        <LaterLevel area="integrations" />
      </div>
    </div>
  );
}
