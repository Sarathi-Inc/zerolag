"use client";

import { useEffect, useState } from "react";
import { toast } from "sonner";
import { ChevronLeft, Lock, Plug, Search } from "lucide-react";
import { listToolCatalog, type ToolCatalogItem } from "@/lib/data";
import { Button } from "@/components/ui/button";
import { Input } from "@/components/ui/input";
import { Sheet, SheetContent, SheetDescription, SheetHeader, SheetTitle } from "@/components/ui/sheet";

export function ToolCatalogSheet({
  open,
  onOpenChange,
  connectedNames,
  onAdd,
}: {
  open: boolean;
  onOpenChange: (open: boolean) => void;
  connectedNames: string[];
  onAdd: (catalogId: string, secret: string) => Promise<void> | void;
}) {
  return (
    <Sheet open={open} onOpenChange={onOpenChange}>
      <SheetContent className="w-full overflow-y-auto sm:max-w-md">
        <CatalogBody connectedNames={connectedNames} onAdd={onAdd} onDone={() => onOpenChange(false)} />
      </SheetContent>
    </Sheet>
  );
}

// Mounted only while the sheet is open, so the chosen tool and typed secret reset on close.
function CatalogBody({
  connectedNames,
  onAdd,
  onDone,
}: {
  connectedNames: string[];
  onAdd: (catalogId: string, secret: string) => Promise<void> | void;
  onDone: () => void;
}) {
  const [catalog, setCatalog] = useState<ToolCatalogItem[] | null>(null);
  const [query, setQuery] = useState("");
  const [chosen, setChosen] = useState<ToolCatalogItem | null>(null);
  const [secret, setSecret] = useState("");
  const [busy, setBusy] = useState(false);

  useEffect(() => {
    let live = true;
    listToolCatalog().then((c) => live && setCatalog(c));
    return () => {
      live = false;
    };
  }, []);

  async function save() {
    if (!chosen) return;
    setBusy(true);
    try {
      await onAdd(chosen.id, secret);
      onDone();
    } catch {
      setBusy(false);
      toast("Couldn't save — try again");
    }
  }

  if (chosen) {
    return (
      <>
        <SheetHeader className="pr-14">
          <SheetTitle className="text-xl font-semibold">Add a tool</SheetTitle>
          <SheetDescription>Connect {chosen.name}</SheetDescription>
        </SheetHeader>
        <form
          className="flex flex-1 flex-col gap-4 px-4 pb-4"
          onSubmit={(e) => {
            e.preventDefault();
            save();
          }}
        >
          <button
            type="button"
            onClick={() => {
              setChosen(null);
              setSecret("");
            }}
            className="flex w-fit items-center gap-1 text-[13px] text-muted hover:text-text"
          >
            <ChevronLeft className="size-4" aria-hidden="true" /> Back to the catalog
          </button>
          <h3 className="text-[15px] font-semibold text-text">{chosen.name}</h3>
          <p className="text-[13px] text-muted">{chosen.description}</p>
          <div>
            <p className="text-[13px] font-medium text-text">Permissions</p>
            <ul className="mt-1 flex flex-wrap gap-1.5">
              {chosen.scopes.map((s) => (
                <li key={s} className="rounded-full bg-surface-muted px-2.5 py-0.5 font-mono text-xs text-text">
                  {s}
                </li>
              ))}
            </ul>
          </div>
          {chosen.secretLabel ? (
            <div className="flex flex-col gap-2">
              <label htmlFor="tool-secret" className="text-[13px] font-medium text-text">
                {chosen.secretLabel}
              </label>
              <Input
                id="tool-secret"
                type="password"
                autoComplete="off"
                value={secret}
                onChange={(e) => setSecret(e.target.value)}
              />
              <p className="flex items-center gap-1.5 text-[13px] text-muted">
                <Lock className="size-3.5" aria-hidden="true" /> Saved securely and never shown again.
              </p>
            </div>
          ) : (
            <p className="text-[13px] text-muted">You will sign in with the provider to approve access.</p>
          )}
          <div className="mt-auto flex justify-end gap-2">
            <Button type="button" variant="secondary" onClick={onDone}>
              Cancel
            </Button>
            <Button type="submit" disabled={busy || (!!chosen.secretLabel && secret.length === 0)}>
              Save
            </Button>
          </div>
        </form>
      </>
    );
  }

  const q = query.trim().toLowerCase();
  const shown = catalog?.filter((c) => !q || `${c.name} ${c.description}`.toLowerCase().includes(q));
  return (
    <>
      <SheetHeader className="pr-14">
        <SheetTitle className="text-xl font-semibold">Add a tool</SheetTitle>
        <SheetDescription>Pick something for the agent to use.</SheetDescription>
      </SheetHeader>
      <div className="flex flex-col gap-3 px-4 pb-4">
        <div className="relative">
          <Search className="pointer-events-none absolute top-1/2 left-3 size-4 -translate-y-1/2 text-muted" aria-hidden="true" />
          <Input
            type="search"
            aria-label="Search tools"
            placeholder="Search tools"
            className="pl-9"
            value={query}
            onChange={(e) => setQuery(e.target.value)}
          />
        </div>
        {shown?.length === 0 ? <p className="py-6 text-center text-[13px] text-muted">No tools found.</p> : null}
        <ul className="flex flex-col gap-2">
          {shown?.map((c) => {
            const added = connectedNames.includes(c.name);
            return (
              <li key={c.id}>
                <button
                  type="button"
                  disabled={added}
                  onClick={() => setChosen(c)}
                  className="flex w-full items-center gap-3 rounded-card border border-border bg-surface p-3 text-left hover:bg-surface-muted disabled:opacity-60"
                >
                  <span className="flex size-9 shrink-0 items-center justify-center rounded-input bg-primary-soft text-primary">
                    <Plug className="size-[18px]" aria-hidden="true" />
                  </span>
                  <span className="min-w-0 flex-1">
                    <span className="block truncate text-[15px] font-medium text-text">{c.name}</span>
                    <span className="block truncate text-[13px] text-muted">{added ? "Already connected" : c.description}</span>
                  </span>
                </button>
              </li>
            );
          })}
        </ul>
      </div>
    </>
  );
}
