"use client";

import { AssistantChat } from "@/components/studio/assistant/chat";
import { AssistantPermissions } from "@/components/studio/assistant/permissions";

export default function Page() {
  return (
    <div className="flex flex-col gap-10">
      <AssistantChat />
      <div className="mx-auto w-full max-w-[1100px] md:pl-62">
        <AssistantPermissions />
      </div>
    </div>
  );
}
