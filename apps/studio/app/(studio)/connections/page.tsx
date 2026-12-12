"use client";

import { Suspense } from "react";
import { ConnectionsPage } from "@/components/studio/connections/connections-page";

export default function Page() {
  return (
    <Suspense>
      <ConnectionsPage />
    </Suspense>
  );
}
