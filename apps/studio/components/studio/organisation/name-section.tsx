"use client";

import { useState } from "react";
import { renameOrganisation, type Organisation } from "@/lib/organisation";
import { Button } from "@/components/ui/button";
import { Input } from "@/components/ui/input";
import { useAct } from "./organisation-view";

export const SECTION_H = "font-mono text-[11.5px] font-bold tracking-[0.08em] text-ink-3 uppercase";

export function NameSection({ org, isAdmin, reload }: { org: Organisation; isAdmin: boolean; reload: () => Promise<void> }) {
  const [name, setName] = useState(org.name);
  const { busy, act } = useAct(reload);
  return (
    <section aria-labelledby="org-name-h" className="flex flex-col gap-3">
      <h2 id="org-name-h" className={SECTION_H}>
        Name
      </h2>
      {isAdmin ? (
        <form
          className="flex gap-2"
          onSubmit={(e) => {
            e.preventDefault();
            void act(() => renameOrganisation(name.trim()));
          }}
        >
          <Input aria-label="Organisation name" value={name} onChange={(e) => setName(e.target.value)} maxLength={80} />
          <Button type="submit" variant="secondary" disabled={busy || name.trim() === org.name}>
            Save
          </Button>
        </form>
      ) : (
        <p className="text-[17px] font-semibold text-text">{org.name}</p>
      )}
    </section>
  );
}
