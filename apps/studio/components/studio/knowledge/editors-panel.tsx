"use client";

import { useEffect, useState } from "react";
import { errorMessage } from "@/lib/api";
import { addEditor, getEditors, removeEditor, type CollectionEditor, type KnowledgeBase } from "@/lib/knowledge";
import { ConfirmDialog } from "@/components/studio/confirm-dialog";
import { FieldError } from "@/components/studio/field-error";
import { Button } from "@/components/ui/button";
import { Input } from "@/components/ui/input";
import { Skeleton } from "@/components/ui/skeleton";

export const EDITORS_TITLE = "Editors";

/** What editors may do, for the panel's line. */
export const editorsLine = (kb: Pick<KnowledgeBase, "group">) =>
  kb.group === "personal"
    ? "Editors add and remove documents and rename it. Only you choose them."
    : "Editors add and remove documents, rename it, and choose other editors.";

/** Who edits a collection (shown at manage): add a colleague by email, remove one. The API's
 *  sentence shows when someone isn't in the group or the collection is full. */
export function EditorsPanel({ kb }: { kb: Pick<KnowledgeBase, "id" | "name" | "group"> }) {
  const [editors, setEditors] = useState<CollectionEditor[] | null>(null);
  const [email, setEmail] = useState("");
  const [busy, setBusy] = useState(false);
  const [error, setError] = useState<string | null>(null);
  const [removing, setRemoving] = useState<CollectionEditor | null>(null);

  useEffect(() => {
    let live = true;
    getEditors(kb.id).then(
      (r) => live && setEditors(r.editors),
      (e) => live && setError(errorMessage(e, "Zerolag couldn't load this collection's editors — try again.")),
    );
    return () => {
      live = false;
    };
  }, [kb.id]);

  async function add() {
    const who = email.trim();
    if (!who || busy) return;
    setBusy(true);
    setError(null);
    try {
      setEditors((await addEditor(kb.id, who)).editors);
      setEmail("");
    } catch (e) {
      setError(errorMessage(e, "Zerolag couldn't add them — try again."));
    } finally {
      setBusy(false);
    }
  }

  async function remove(editor: CollectionEditor) {
    setBusy(true);
    setError(null);
    try {
      await removeEditor(kb.id, editor.user_id);
      setEditors((prev) => (prev ?? []).filter((e) => e.user_id !== editor.user_id));
    } catch (e) {
      setError(errorMessage(e, "Zerolag couldn't remove them — try again."));
    } finally {
      setBusy(false);
    }
  }

  return (
    <section
      aria-labelledby="kb-editors-h"
      className="flex flex-col gap-2 rounded-card border border-border bg-surface p-4 sm:p-5"
    >
      <h3 id="kb-editors-h" className="text-[15px] font-semibold text-text">
        {EDITORS_TITLE}
      </h3>
      <p className="text-[13px] text-muted">{editorsLine(kb)}</p>
      <form
        className="flex items-center gap-2"
        onSubmit={(e) => {
          e.preventDefault();
          void add();
        }}
      >
        <Input
          type="email"
          aria-label="Colleague's email"
          placeholder="Colleague's email"
          value={email}
          onChange={(e) => {
            setEmail(e.target.value);
            setError(null);
          }}
          aria-describedby={error ? "kb-editors-error" : undefined}
          aria-invalid={error ? true : undefined}
        />
        <Button type="submit" disabled={busy || email.trim() === ""}>
          Add
        </Button>
      </form>
      {error ? <FieldError id="kb-editors-error">{error}</FieldError> : null}
      {!editors ? (
        error ? null : (
          <Skeleton className="h-12 rounded-card" />
        )
      ) : editors.length === 0 ? (
        <p className="text-[13px] text-muted">No editors yet.</p>
      ) : (
        <ul aria-label={EDITORS_TITLE} className="divide-y divide-border rounded-card border border-border">
          {editors.map((e) => (
            <li key={e.user_id} className="flex items-center gap-3 px-3 py-2">
              <span className="min-w-0 flex-1 truncate text-[14px] text-text">{e.email}</span>
              <Button
                variant="tertiary"
                size="sm"
                disabled={busy}
                aria-label={`Remove ${e.email}`}
                onClick={() => setRemoving(e)}
              >
                Remove
              </Button>
            </li>
          ))}
        </ul>
      )}
      <ConfirmDialog
        open={removing !== null}
        onOpenChange={(o) => !o && setRemoving(null)}
        title={removing ? `Remove ${removing.email}?` : ""}
        description={`They stop editing ${kb.name}. You can add them again later.`}
        confirmLabel="Remove"
        destructive
        onConfirm={async () => {
          const who = removing;
          setRemoving(null);
          if (who) await remove(who);
        }}
      />
    </section>
  );
}
