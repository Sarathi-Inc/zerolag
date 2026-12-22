"use client";

import { useCallback, useEffect, useState } from "react";
import { toast } from "sonner";
import { errorMessage } from "@/lib/api";
import {
  FORMER_MEMBERS,
  HAND_OVER,
  getFormerMembers,
  getHandover,
  type FormerMember,
  type HandoverCandidates,
  type Organisation,
} from "@/lib/organisation";
import { Button } from "@/components/ui/button";
import { SECTION_H } from "./name-section";
import { HandoverDialog } from "./handover-dialog";

export const thingsLine = (n: number) => (n === 1 ? "1 thing shared with your organisation" : `${n} things shared with your organisation`);

/** The list itself, for admins: people who left but still own things shared here. Hidden when empty. */
export function FormerMembersList({ people, onHandOver }: { people: FormerMember[]; onHandOver: (p: FormerMember) => void }) {
  if (people.length === 0) return null;
  return (
    <section aria-labelledby="org-former-h" className="flex flex-col gap-3">
      <h2 id="org-former-h" className={SECTION_H}>
        {FORMER_MEMBERS}
      </h2>
      <ul className="flex flex-col gap-2">
        {people.map((p) => (
          <li key={p.user_id} className="flex flex-wrap items-center gap-3 rounded-card border border-border bg-surface px-4 py-2.5">
            <span className="min-w-0 flex-1 truncate text-[15px] text-text">
              {p.email}
              <span className="ml-2 text-[13px] text-muted">{thingsLine(p.things)}</span>
            </span>
            <Button variant="secondary" size="sm" onClick={() => onHandOver(p)}>
              {HAND_OVER}
            </Button>
          </li>
        ))}
      </ul>
    </section>
  );
}

/** Admins only: loads the former members and hands their things over to a current member. */
export function FormerMembersSection({ org, reload }: { org: Organisation; reload: () => Promise<void> }) {
  const [people, setPeople] = useState<FormerMember[]>([]);
  const [giving, setGiving] = useState<{ person: FormerMember; candidates: HandoverCandidates } | null>(null);
  const load = useCallback(async () => {
    try {
      setPeople(await getFormerMembers());
    } catch {
      setPeople([]);
    }
  }, []);
  useEffect(() => {
    let live = true;
    getFormerMembers().then(
      (p) => live && setPeople(p),
      () => live && setPeople([]),
    );
    return () => {
      live = false;
    };
  }, []);

  async function open(p: FormerMember) {
    try {
      const c = await getHandover(p.user_id);
      if (c) setGiving({ person: p, candidates: c });
      else await load();
    } catch (e) {
      toast(errorMessage(e));
    }
  }

  return (
    <>
      <FormerMembersList people={people} onHandOver={(p) => void open(p)} />
      {giving ? (
        <HandoverDialog
          key={giving.person.user_id}
          open
          onOpenChange={(o) => !o && setGiving(null)}
          org={org}
          giver={giving.person}
          candidates={giving.candidates}
          onDone={async () => {
            await Promise.all([load(), reload()]);
          }}
        />
      ) : null}
    </>
  );
}
