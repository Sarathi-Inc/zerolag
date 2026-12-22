"use client";

import { useEffect, useState } from "react";
import { toast } from "sonner";
import { errorMessage } from "@/lib/api";
import { audienceOptions, currentAudience, needsConfirm, type AudienceValue, type Shares } from "@/lib/data";
import { getCollectionShares, setCollectionShare, type KnowledgeBase } from "@/lib/knowledge";
import { ConfirmDialog } from "@/components/studio/confirm-dialog";
import { FieldError } from "@/components/studio/field-error";
import { RadioGroup, RadioGroupItem } from "@/components/ui/radio-group";
import { Skeleton } from "@/components/ui/skeleton";

export const COLLECTION_SHARE_LINE =
  "They can read and search it and connect it to their own agents. Only you change who it reaches.";

type CollectionShares = Pick<Shares, "audiences" | "shares">;

/** The agent Share dialog's choices, worded as the create dialog's: Everyone at <organisation>. */
export const collectionAudienceOptions = (s: Pick<Shares, "audiences">) =>
  audienceOptions(s).map((o) => (o.value === "organisation" ? { ...o, label: o.label.replace(/^Everyone in /, "Everyone at ") } : o));

/** Share a personal collection with the owner's organisation or one department, for use. The
 *  same choices as the agent Share dialog (Only you, Everyone at <organisation>, each
 *  department); reaching more people is confirmed first, going back to Only you withdraws it. */
export function CollectionShare({ kb }: { kb: Pick<KnowledgeBase, "id" | "name"> }) {
  const [shares, setShares] = useState<CollectionShares | null>(null);
  const [busy, setBusy] = useState(false);
  const [error, setError] = useState<string | null>(null);
  const [asking, setAsking] = useState<AudienceValue | null>(null);
  const value = shares ? currentAudience(shares) : "only_me";

  useEffect(() => {
    let live = true;
    getCollectionShares(kb.id).then(
      (s) => live && setShares(s),
      (e) => live && setError(errorMessage(e, "Zerolag couldn't load who can read this collection — try again.")),
    );
    return () => {
      live = false;
    };
  }, [kb.id]);

  async function choose(next: AudienceValue) {
    setBusy(true);
    setError(null);
    try {
      setShares(await setCollectionShare(kb.id, next));
      toast(next === "only_me" ? "Only you can read it now" : "Shared");
    } catch (e) {
      setError(errorMessage(e, "Zerolag couldn't change who can read it — try again."));
    } finally {
      setBusy(false);
    }
  }

  const options = shares ? collectionAudienceOptions(shares) : [];
  const label = asking ? options.find((o) => o.value === asking)?.label : null;
  return (
    <section aria-labelledby="kb-share-h" className="flex flex-col gap-2 rounded-card border border-border bg-surface p-4 sm:p-5">
      <h3 id="kb-share-h" className="text-[15px] font-semibold text-text">
        Who can read it
      </h3>
      {!shares ? (
        error ? null : (
          <Skeleton className="h-20 rounded-card" />
        )
      ) : (
        <RadioGroup
          aria-labelledby="kb-share-h"
          value={value}
          onValueChange={(next) => (needsConfirm(value, next) ? setAsking(next) : void choose(next))}
          disabled={busy}
          className="gap-2.5"
        >
          {options.map((o) => (
            <label key={o.value} className="flex cursor-pointer items-center gap-2.5 text-[14px] text-text">
              <RadioGroupItem value={o.value} />
              {o.label}
            </label>
          ))}
        </RadioGroup>
      )}
      <p className="text-[13px] text-muted">{COLLECTION_SHARE_LINE}</p>
      {error ? <FieldError id="kb-share-error">{error}</FieldError> : null}
      <ConfirmDialog
        open={asking !== null}
        onOpenChange={(o) => !o && setAsking(null)}
        title={label ? `Share ${kb.name} with ${label}?` : ""}
        description={COLLECTION_SHARE_LINE}
        confirmLabel="Share"
        onConfirm={async () => {
          const next = asking;
          setAsking(null);
          if (next) await choose(next);
        }}
      />
    </section>
  );
}
