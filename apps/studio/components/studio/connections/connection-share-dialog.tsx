"use client";

import { useEffect, useState } from "react";
import { toast } from "sonner";
import { api, errorMessage } from "@/lib/api";
import { audienceOptions, type AudienceValue } from "@/lib/data/sharing";
import {
  APPROVER_LABEL,
  APPROVER_ME,
  CALLS_TITLE,
  LEVEL_HELP,
  LEVEL_LABELS,
  NO_CALLS,
  SHARE_LINE,
  approverBody,
  callLine,
  connectionAudience,
  getConnectionShares,
  levelOf,
  setConnectionShares,
  type ConnectionLevel,
  type ConnectionShares,
} from "@/lib/connections";
import { getOrganisation, type OrgMember } from "@/lib/organisation";
import { FieldError } from "@/components/studio/field-error";
import { Dialog, DialogContent, DialogDescription, DialogHeader, DialogTitle } from "@/components/ui/dialog";
import { RadioGroup, RadioGroupItem } from "@/components/ui/radio-group";
import { Select, SelectContent, SelectItem, SelectTrigger, SelectValue } from "@/components/ui/select";
import { Skeleton } from "@/components/ui/skeleton";

const LEVELS: ConnectionLevel[] = ["read", "draft", "act"];

/** Share a connection (its owner only) with the organisation or one department at a level, and
 *  say who approves the actions. Changes apply at once; withdrawing stops colleagues' next call.
 *  Below: what colleagues did through it (never the details they sent). */
export function ConnectionShareDialog({
  id,
  label,
  open,
  onOpenChange,
}: {
  id: string;
  label: string;
  open: boolean;
  onOpenChange: (open: boolean) => void;
}) {
  const [shares, setShares] = useState<ConnectionShares | null>(null);
  const [people, setPeople] = useState<OrgMember[]>([]);
  const [me, setMe] = useState<string | null>(null);
  const [busy, setBusy] = useState(false);
  const [error, setError] = useState<string | null>(null);
  const audience = shares ? connectionAudience(shares) : "only_me";
  const level = shares ? levelOf(shares) : "read";
  const approver = shares?.shares[0]?.approver_id ?? "me";

  useEffect(() => {
    if (!open) return;
    let live = true;
    getConnectionShares(id).then(
      (s) => live && setShares(s),
      (e) => live && setError(errorMessage(e, "Zerolag couldn't load who can use it. Try again.")),
    );
    getOrganisation().then(
      (o) => live && setPeople(o.members),
      () => undefined,
    );
    api<{ id?: string }>("/api/auth/me").then(
      (m) => live && setMe(m.id ?? null),
      () => undefined,
    );
    return () => {
      live = false;
    };
  }, [open, id]);

  async function apply(v: AudienceValue, l: ConnectionLevel, who: string) {
    setBusy(true);
    setError(null);
    try {
      setShares(await setConnectionShares(id, v, l, approverBody(who)));
      toast(v === "only_me" ? "Only you can use it now" : "Shared");
    } catch (e) {
      setError(errorMessage(e, "Zerolag couldn't change who can use it. Try again."));
    } finally {
      setBusy(false);
    }
  }

  return (
    <Dialog open={open} onOpenChange={(o) => !busy && onOpenChange(o)}>
      <DialogContent className="sm:max-w-lg">
        <DialogHeader>
          <DialogTitle className="text-xl font-semibold">Share {label}</DialogTitle>
          <DialogDescription>{SHARE_LINE}</DialogDescription>
        </DialogHeader>
        <div className="flex flex-col gap-5">
          <section aria-labelledby="cn-audience-h" className="flex flex-col gap-2">
            <h3 id="cn-audience-h" className="text-[15px] font-semibold text-text">
              Who can use it
            </h3>
            {!shares ? (
              error ? null : <Skeleton className="h-20 rounded-card" />
            ) : (
              <RadioGroup
                aria-labelledby="cn-audience-h"
                value={audience}
                onValueChange={(v) => void apply(v, level, approver)}
                disabled={busy}
                className="gap-2.5"
              >
                {audienceOptions(shares).map((o) => (
                  <label key={o.value} className="flex cursor-pointer items-center gap-2.5 text-[14px] text-text">
                    <RadioGroupItem value={o.value} />
                    {o.label}
                  </label>
                ))}
              </RadioGroup>
            )}
          </section>

          {shares && audience !== "only_me" ? (
            <>
              <section aria-labelledby="cn-level-h" className="flex flex-col gap-2">
                <h3 id="cn-level-h" className="text-[15px] font-semibold text-text">
                  What they can do
                </h3>
                <RadioGroup
                  aria-labelledby="cn-level-h"
                  value={level}
                  onValueChange={(l) => void apply(audience, l as ConnectionLevel, approver)}
                  disabled={busy}
                  className="gap-2.5"
                >
                  {LEVELS.map((l) => (
                    <label key={l} className="flex cursor-pointer items-start gap-2.5 text-[14px] text-text">
                      <RadioGroupItem value={l} className="mt-0.5" />
                      <span>
                        {LEVEL_LABELS[l]}
                        <span className="block text-[13px] text-muted">{LEVEL_HELP[l]}</span>
                      </span>
                    </label>
                  ))}
                </RadioGroup>
              </section>
              {level === "act" ? (
                <section aria-labelledby="cn-approver-h" className="flex flex-col gap-2">
                  <h3 id="cn-approver-h" className="text-[15px] font-semibold text-text">
                    {APPROVER_LABEL}
                  </h3>
                  <Select value={approver} disabled={busy} onValueChange={(who) => void apply(audience, level, who)}>
                    <SelectTrigger aria-labelledby="cn-approver-h" className="w-full">
                      <SelectValue />
                    </SelectTrigger>
                    <SelectContent>
                      <SelectItem value="me">{APPROVER_ME}</SelectItem>
                      {people
                        .filter((p) => p.user_id !== me)
                        .map((p) => (
                          <SelectItem key={p.user_id} value={p.user_id}>
                            {p.email}
                          </SelectItem>
                        ))}
                    </SelectContent>
                  </Select>
                </section>
              ) : null}
            </>
          ) : null}
          {error ? <FieldError id="cn-share-error">{error}</FieldError> : null}

          {shares ? (
            <section aria-labelledby="cn-calls-h" className="flex flex-col gap-2">
              <h3 id="cn-calls-h" className="text-[15px] font-semibold text-text">
                {CALLS_TITLE}
              </h3>
              {shares.calls.length === 0 ? (
                <p className="text-[13px] text-muted">{NO_CALLS}</p>
              ) : (
                <ul aria-labelledby="cn-calls-h" className="max-h-56 divide-y divide-border overflow-y-auto rounded-card border border-border">
                  {shares.calls.map((c, i) => (
                    <li key={i} className="px-3 py-2 text-[13px] break-words text-text">
                      {callLine(c)}
                    </li>
                  ))}
                </ul>
              )}
            </section>
          ) : null}
        </div>
      </DialogContent>
    </Dialog>
  );
}
