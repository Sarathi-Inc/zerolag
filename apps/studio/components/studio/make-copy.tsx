"use client";

import { useState } from "react";
import { useRouter } from "next/navigation";
import { CopyPlus } from "lucide-react";
import { toast } from "sonner";
import { errorMessage } from "@/lib/api";
import { COPY_FAILED, MAKE_A_COPY, copyAgent, oneCopyAtATime } from "@/lib/data";
import { Button } from "@/components/ui/button";

/** Make a copy: the person's own copy of this agent (they pay for its build), then its page.
 *  Disabled while the copy is made, so a double click makes one copy. */
export function MakeCopyButton({ projectId, size }: { projectId: string; size?: "sm" }) {
  const router = useRouter();
  const [copying, setCopying] = useState(false);
  const [copy] = useState(() =>
    oneCopyAtATime(
      copyAgent,
      (id, message) => {
        toast(message);
        router.push(`/agents/${id}`);
      },
      (e) => {
        setCopying(false);
        toast(errorMessage(e, COPY_FAILED));
      },
    ),
  );
  return (
    <Button
      variant="secondary"
      size={size}
      disabled={copying}
      onClick={() => {
        setCopying(true);
        void copy(projectId);
      }}
    >
      <CopyPlus aria-hidden="true" /> {MAKE_A_COPY}
    </Button>
  );
}
