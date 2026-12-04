"use client";

import { PageHeader } from "@/components/studio/page-header";
import { BrowserPage } from "@/components/studio/browser/browser-page";

export default function Page() {
  return (
    <div className="flex flex-col gap-6">
      <PageHeader title="Browser" description="Jobs your agents do in a web browser, and the logins they can use." />
      <BrowserPage />
    </div>
  );
}
