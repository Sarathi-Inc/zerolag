"use client";

import { useState } from "react";
import { toast } from "sonner";
import { errorMessage } from "@/lib/api";
import { deleteThreadMemories } from "@/lib/memory";
import { ConfirmDialog } from "@/components/studio/confirm-dialog";
import { Button } from "@/components/ui/button";

export const FORGET_LABEL = "Forget what this task taught";

/** Deletes the memories this task saved, after a confirm. */
export async function forgetTaught(threadId: string): Promise<void> {
  try {
    const r = await deleteThreadMemories(threadId);
    toast(r.deleted === 1 ? "Deleted 1 memory." : `Deleted ${r.deleted} memories.`);
  } catch (e) {
    toast(errorMessage(e));
  }
}

/** The button and its confirm, as props only (for tests). */
export function ForgetTaughtView({
  open,
  onOpenChange,
  onConfirm,
}: {
  open: boolean;
  onOpenChange: (open: boolean) => void;
  onConfirm: () => Promise<void>;
}) {
  return (
    <>
      <Button
        variant="tertiary"
        size="sm"
        className="mt-2 -ml-3 h-auto min-h-8 max-w-full py-1.5 text-left whitespace-normal"
        onClick={() => onOpenChange(true)}
      >
        {FORGET_LABEL}
      </Button>
      <ConfirmDialog
        open={open}
        onOpenChange={onOpenChange}
        title={FORGET_LABEL}
        description="Memories Zerolag saved from this task will be deleted."
        confirmLabel="Delete"
        destructive
        onConfirm={onConfirm}
      />
    </>
  );
}

export function ForgetTaught({ threadId }: { threadId: string }) {
  const [open, setOpen] = useState(false);
  return <ForgetTaughtView open={open} onOpenChange={setOpen} onConfirm={() => forgetTaught(threadId)} />;
}
