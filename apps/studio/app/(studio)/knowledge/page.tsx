import { Suspense } from "react";
import { KbList } from "@/components/studio/knowledge/kb-list";

export default function Page() {
  // The selected collection lives in the address (?kb=), read on the client.
  return (
    <Suspense>
      <KbList />
    </Suspense>
  );
}
