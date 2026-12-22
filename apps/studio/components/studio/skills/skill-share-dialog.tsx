"use client";

import { useEffect, useState } from "react";
import { toast } from "sonner";
import { errorMessage } from "@/lib/api";
import { audienceOptions, COEDITOR_LEFT, COEDITOR_PLACEHOLDER, COEDITORS_TITLE, currentAudience, NO_COEDITORS, type AudienceValue } from "@/lib/data";
import {
  SKILL_COEDITOR_LINE,
  SKILL_EDIT_LINE,
  SKILL_LEVEL_LABELS,
  SKILL_SHARE_LINE,
  addSkillCoeditor,
  currentLevel,
  getSkillShares,
  removeSkillCoeditor,
  setSkillShares,
  type ShareLevel,
  type SkillShares,
} from "@/lib/skills";
import { FieldError } from "@/components/studio/field-error";
import { Button } from "@/components/ui/button";
import { Dialog, DialogContent, DialogDescription, DialogHeader, DialogTitle } from "@/components/ui/dialog";
import { Input } from "@/components/ui/input";
import { RadioGroup, RadioGroupItem } from "@/components/ui/radio-group";
import { Skeleton } from "@/components/ui/skeleton";

/** Share a skill (its owner only): with the organisation or one department, to use or to edit,
 *  and co-editors by email. Changes apply at once; withdrawing stops agents using it from their
 *  next run. */
export function SkillShareDialog({ name, open, onOpenChange }: { name: string; open: boolean; onOpenChange: (open: boolean) => void }) {
  const [shares, setShares] = useState<SkillShares | null>(null);
  const [busy, setBusy] = useState(false);
  const [error, setError] = useState<string | null>(null);
  const [email, setEmail] = useState("");
  const [emailError, setEmailError] = useState<string | null>(null);
  const audience = shares ? currentAudience(shares) : "only_me";
  const level = shares ? currentLevel(shares) : "use";

  useEffect(() => {
    if (!open) return;
    let live = true;
    getSkillShares(name).then(
      (s) => live && setShares(s),
      (e) => live && setError(errorMessage(e, "Zerolag couldn't load who can use it — try again.")),
    );
    return () => {
      live = false;
    };
  }, [open, name]);

  async function run(call: () => Promise<SkillShares | void>, fallback: string, onError = setError): Promise<boolean> {
    setBusy(true);
    onError(null);
    try {
      const next = await call();
      setShares(next ?? (await getSkillShares(name)));
      return true;
    } catch (e) {
      onError(errorMessage(e, fallback));
      return false;
    } finally {
      setBusy(false);
    }
  }

  const choose = (v: AudienceValue, l: ShareLevel) =>
    run(() => setSkillShares(name, v, l), "Zerolag couldn't change who can use it — try again.").then(
      (ok) => ok && toast(v === "only_me" ? "Only you can use it now" : "Shared"),
    );

  return (
    <Dialog open={open} onOpenChange={(o) => !busy && onOpenChange(o)}>
      <DialogContent className="sm:max-w-lg">
        <DialogHeader>
          <DialogTitle className="text-xl font-semibold">Share {name}</DialogTitle>
          <DialogDescription>{SKILL_SHARE_LINE}</DialogDescription>
        </DialogHeader>
        <div className="flex flex-col gap-5">
          <section aria-labelledby="sk-audience-h" className="flex flex-col gap-2">
            <h3 id="sk-audience-h" className="text-[15px] font-semibold text-text">
              Who can use it
            </h3>
            {!shares ? (
              <Skeleton className="h-20 rounded-card" />
            ) : (
              <>
                <RadioGroup
                  aria-labelledby="sk-audience-h"
                  value={audience}
                  onValueChange={(v) => void choose(v, level)}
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
                {audience !== "only_me" ? (
                  <RadioGroup
                    aria-label="What they can do"
                    value={level}
                    onValueChange={(l) => void choose(audience, l as ShareLevel)}
                    disabled={busy}
                    className="flex gap-4 pt-1"
                  >
                    {(["use", "edit"] as const).map((l) => (
                      <label key={l} className="flex cursor-pointer items-center gap-2 text-[14px] text-text">
                        <RadioGroupItem value={l} />
                        {SKILL_LEVEL_LABELS[l]}
                      </label>
                    ))}
                  </RadioGroup>
                ) : null}
              </>
            )}
            <p className="text-[13px] text-muted">{SKILL_EDIT_LINE}</p>
            {error ? <FieldError id="sk-share-error">{error}</FieldError> : null}
          </section>

          <section aria-labelledby="sk-coed-h" className="flex flex-col gap-2">
            <h3 id="sk-coed-h" className="text-[15px] font-semibold text-text">
              {COEDITORS_TITLE}
            </h3>
            <p className="text-[13px] text-muted">{SKILL_COEDITOR_LINE}</p>
            <form
              className="flex items-center gap-2"
              onSubmit={(e) => {
                e.preventDefault();
                const who = email.trim();
                if (!who || busy) return;
                void run(() => addSkillCoeditor(name, who), "Zerolag couldn't add them — try again.", setEmailError).then(
                  (ok) => ok && setEmail(""),
                );
              }}
            >
              <Input
                type="email"
                aria-label={COEDITOR_PLACEHOLDER}
                placeholder={COEDITOR_PLACEHOLDER}
                value={email}
                onChange={(e) => setEmail(e.target.value)}
                aria-describedby={emailError ? "sk-coed-error" : undefined}
                aria-invalid={emailError ? true : undefined}
              />
              <Button type="submit" disabled={busy || email.trim() === ""}>
                Add
              </Button>
            </form>
            {emailError ? <FieldError id="sk-coed-error">{emailError}</FieldError> : null}
            {!shares ? (
              <Skeleton className="h-12 rounded-card" />
            ) : shares.coeditors.length === 0 ? (
              <p className="text-[13px] text-muted">{NO_COEDITORS}</p>
            ) : (
              <ul aria-label={COEDITORS_TITLE} className="divide-y divide-border rounded-card border border-border">
                {shares.coeditors.map((c) => (
                  <li key={c.share_id} className="flex items-center gap-3 px-3 py-2">
                    <span className="min-w-0 flex-1 truncate text-[14px] text-text">{c.email}</span>
                    {c.live ? null : <span className="text-[12.5px] text-muted">{COEDITOR_LEFT}</span>}
                    <Button
                      variant="tertiary"
                      size="sm"
                      disabled={busy}
                      aria-label={`Remove ${c.email}`}
                      onClick={() => void run(() => removeSkillCoeditor(name, c.share_id), "Zerolag couldn't remove them — try again.")}
                    >
                      Remove
                    </Button>
                  </li>
                ))}
              </ul>
            )}
          </section>
        </div>
      </DialogContent>
    </Dialog>
  );
}
