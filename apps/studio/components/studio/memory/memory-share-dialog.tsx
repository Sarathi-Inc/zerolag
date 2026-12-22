"use client";

import { useEffect, useState } from "react";
import { toast } from "sonner";
import { errorMessage } from "@/lib/api";
import { audienceOptions, currentAudience, type AudienceValue } from "@/lib/data/sharing";
import { MEMORY_SHARE_LINE, getMemoryShares, setMemoryShares, type MemoryShares } from "@/lib/memory";
import { FieldError } from "@/components/studio/field-error";
import { Dialog, DialogContent, DialogDescription, DialogHeader, DialogTitle } from "@/components/ui/dialog";
import { RadioGroup, RadioGroupItem } from "@/components/ui/radio-group";
import { Skeleton } from "@/components/ui/skeleton";

/** Share one fact (its owner only) with the organisation or a department, read only. Changes
 *  apply at once; withdrawing takes effect on the colleague's next recall. */
export function MemoryShareDialog({
  id,
  open,
  onOpenChange,
  onChanged,
}: {
  id: string;
  open: boolean;
  onOpenChange: (open: boolean) => void;
  onChanged: () => void;
}) {
  const [shares, setShares] = useState<MemoryShares | null>(null);
  const [busy, setBusy] = useState(false);
  const [error, setError] = useState<string | null>(null);
  const audience = shares ? currentAudience(shares) : "only_me";

  useEffect(() => {
    if (!open) return;
    let live = true;
    getMemoryShares(id).then(
      (s) => live && setShares(s),
      (e) => live && setError(errorMessage(e, "Zerolag couldn't load who can see it. Try again.")),
    );
    return () => {
      live = false;
    };
  }, [open, id]);

  async function choose(v: AudienceValue) {
    setBusy(true);
    setError(null);
    try {
      setShares(await setMemoryShares(id, v));
      onChanged();
      toast(v === "only_me" ? "Only you can see it now" : "Shared");
    } catch (e) {
      setError(errorMessage(e, "Zerolag couldn't change who can see it. Try again."));
    } finally {
      setBusy(false);
    }
  }

  return (
    <Dialog open={open} onOpenChange={(o) => !busy && onOpenChange(o)}>
      <DialogContent className="sm:max-w-md">
        <DialogHeader>
          <DialogTitle className="text-xl font-semibold">Share this memory</DialogTitle>
          <DialogDescription>{MEMORY_SHARE_LINE}</DialogDescription>
        </DialogHeader>
        {!shares ? (
          error ? (
            <FieldError id="mem-share-error">{error}</FieldError>
          ) : (
            <Skeleton className="h-20 rounded-card" />
          )
        ) : (
          <div className="flex flex-col gap-2">
            <RadioGroup aria-label="Who can see it" value={audience} onValueChange={(v) => void choose(v)} disabled={busy} className="gap-2.5">
              {audienceOptions(shares).map((o) => (
                <label key={o.value} className="flex cursor-pointer items-center gap-2.5 text-[14px] text-text">
                  <RadioGroupItem value={o.value} />
                  {o.label}
                </label>
              ))}
            </RadioGroup>
            {error ? <FieldError id="mem-share-error">{error}</FieldError> : null}
          </div>
        )}
      </DialogContent>
    </Dialog>
  );
}
