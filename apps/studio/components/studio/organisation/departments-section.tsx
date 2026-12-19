"use client";

import { useState } from "react";
import {
  EVERYONE_NOTE,
  createDepartment,
  deleteDepartment,
  renameDepartment,
  setDepartmentMembers,
  type OrgDepartment,
  type Organisation,
} from "@/lib/organisation";
import { Button } from "@/components/ui/button";
import { Input } from "@/components/ui/input";
import { ConfirmDialog } from "@/components/studio/confirm-dialog";
import { toast } from "sonner";
import { errorMessage } from "@/lib/api";
import { useAct } from "./organisation-view";
import { SECTION_H } from "./name-section";

function Editor({ org, dept, reload, onDone }: { org: Organisation; dept: OrgDepartment; reload: () => Promise<void>; onDone: () => void }) {
  const { busy, act } = useAct(reload);
  const [name, setName] = useState(dept.name);
  const [ids, setIds] = useState<string[]>(dept.member_ids);
  async function save() {
    if (name.trim() !== dept.name && !(await act(() => renameDepartment(dept.id, name.trim())))) return;
    if (await act(() => setDepartmentMembers(dept.id, ids))) onDone();
  }
  return (
    <div className="mt-3 flex flex-col gap-3">
      <Input aria-label={`Name of ${dept.name}`} value={name} onChange={(e) => setName(e.target.value)} />
      <fieldset className="flex flex-col gap-1.5">
        <legend className="mb-1 text-[13px] text-muted">Members</legend>
        {org.members.map((m) => (
          <label key={m.user_id} className="flex items-center gap-2 text-[14px] text-text">
            <input
              type="checkbox"
              checked={ids.includes(m.user_id)}
              onChange={(e) => setIds(e.target.checked ? [...ids, m.user_id] : ids.filter((x) => x !== m.user_id))}
            />
            {m.email}
          </label>
        ))}
      </fieldset>
      <div className="flex gap-2">
        <Button disabled={busy || !name.trim()} onClick={() => void save()}>
          Save
        </Button>
        <Button variant="secondary" onClick={onDone}>
          Cancel
        </Button>
      </div>
    </div>
  );
}

export function DepartmentsSection({ org, isAdmin, reload }: { org: Organisation; isAdmin: boolean; reload: () => Promise<void> }) {
  const { busy, act } = useAct(reload);
  const [editing, setEditing] = useState<string | null>(null);
  const [deleting, setDeleting] = useState<OrgDepartment | null>(null);
  const [name, setName] = useState("");
  const emails = new Map(org.members.map((m) => [m.user_id, m.email]));
  const ordered = [...org.departments].sort((a, b) => Number(b.is_default) - Number(a.is_default));

  return (
    <section aria-labelledby="org-depts-h" className="flex flex-col gap-3">
      <h2 id="org-depts-h" className={SECTION_H}>
        Departments
      </h2>
      <ul className="flex flex-col gap-2">
        {ordered.map((d) => (
          <li key={d.id} className="rounded-card border border-border bg-surface px-4 py-3">
            <div className="flex items-center gap-3">
              <b className="flex-1 text-[15px] font-semibold text-text">{d.name}</b>
              {d.is_default ? (
                <span className="text-[13px] text-muted">{EVERYONE_NOTE}</span>
              ) : isAdmin ? (
                <>
                  <Button variant="secondary" size="sm" onClick={() => setEditing(editing === d.id ? null : d.id)}>
                    Edit
                  </Button>
                  <Button variant="secondary" size="sm" onClick={() => setDeleting(d)}>
                    Delete
                  </Button>
                </>
              ) : null}
            </div>
            {d.is_default ? null : (
              <p className="mt-1 text-[14px] text-muted">
                {d.member_ids.length === 0 ? "No one yet." : d.member_ids.map((id) => emails.get(id) ?? id).join(", ")}
              </p>
            )}
            {isAdmin && editing === d.id && !d.is_default ? (
              <Editor org={org} dept={d} reload={reload} onDone={() => setEditing(null)} />
            ) : null}
          </li>
        ))}
      </ul>
      {isAdmin ? (
        <form
          className="flex gap-2"
          onSubmit={(e) => {
            e.preventDefault();
            if (!name.trim()) return;
            void act(() => createDepartment(name.trim())).then((ok) => ok && setName(""));
          }}
        >
          <Input aria-label="New department" placeholder="New department" value={name} onChange={(e) => setName(e.target.value)} />
          <Button type="submit" variant="secondary" disabled={busy || !name.trim()}>
            Add department
          </Button>
        </form>
      ) : null}
      <ConfirmDialog
        open={deleting !== null}
        onOpenChange={(o) => !o && setDeleting(null)}
        title="Delete department?"
        description={`${deleting?.name ?? "This department"} will be removed. Its people stay in the organisation.`}
        confirmLabel="Delete"
        destructive
        onConfirm={async () => {
          if (!deleting) return;
          try {
            await deleteDepartment(deleting.id);
            await reload();
          } catch (e) {
            toast(errorMessage(e));
          }
        }}
      />
    </section>
  );
}
