"use client";

import { PageHeader } from "@/components/studio/page-header";
import { LaterLevel } from "@/components/studio/later-level";

export default function Page() {
  return (
    <div className="mx-auto w-full max-w-[1100px] pt-6 md:pt-8">
      <PageHeader title="Integrations" description="Connect the systems your agents work with." />
      <div className="mt-6">
        <LaterLevel feature="App integrations" level="Level 5" />
      </div>
    </div>
  );
}
