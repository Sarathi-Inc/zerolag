"use client";

import { Suspense } from "react";
import { HistoryList } from "@/components/studio/delegate/history-list";

/** /delegate/history: a static segment, so it is matched before the dynamic `delegate/[task]`. */
export default function Page() {
  return (
    <div className="mx-auto w-full max-w-[960px] pt-6 pb-16 md:pt-12">
      <Suspense>
        <HistoryList />
      </Suspense>
    </div>
  );
}
