"use client";

import { useState } from "react";
import { errorMessage } from "@/lib/api";
import { addCustom, type Connection, type CustomInput } from "@/lib/connections";
import { Button } from "@/components/ui/button";
import { Input } from "@/components/ui/input";
import {
  Dialog,
  DialogContent,
  DialogDescription,
  DialogFooter,
  DialogHeader,
  DialogTitle,
} from "@/components/ui/dialog";

function Field({ id, label, hint, children }: { id: string; label: string; hint?: string; children: React.ReactNode }) {
  return (
    <div>
      <label htmlFor={id} className="mb-1.5 block text-[13px] font-medium text-text">
        {label}
      </label>
      {children}
      {hint ? <p className="mt-1 text-[13px] text-muted">{hint}</p> : null}
    </div>
  );
}

/** What an AI tool asked to add: its kind, name and address. Never a key: the person types it. */
export interface CustomPrefill {
  kind: "http" | "mcp";
  label: string;
  address: string;
}

export function CustomForm({
  onAdded,
  onClose,
  prefill,
}: {
  onAdded: (c: Connection) => void;
  onClose: () => void;
  /** a connection request's ask: the type and name stay as asked, so the connection answers it */
  prefill?: CustomPrefill | null;
}) {
  const [kind, setKind] = useState<"http" | "mcp">(prefill?.kind ?? "http");
  const [label, setLabel] = useState(prefill?.label ?? "");
  const [address, setAddress] = useState(prefill?.address ?? "");
  const locked = !!prefill;
  const [authHeader, setAuthHeader] = useState("");
  const [authPrefix, setAuthPrefix] = useState("Bearer ");
  const [secret, setSecret] = useState("");
  const [busy, setBusy] = useState(false);
  const [error, setError] = useState<string | null>(null);

  async function submit(e: React.FormEvent) {
    e.preventDefault();
    if (busy || !label.trim() || !address.trim()) return;
    setBusy(true);
    setError(null);
    const input: CustomInput = { kind, label, address, authHeader, authPrefix, secret };
    try {
      onAdded(await addCustom(input));
      onClose();
    } catch (err) {
      setError(errorMessage(err));
    } finally {
      setBusy(false);
    }
  }

  return (
    <form onSubmit={submit} className="grid gap-4">
      <DialogHeader>
        <DialogTitle className="text-xl font-semibold">Add a custom connection</DialogTitle>
        <DialogDescription>
          Connect a service that isn&apos;t in the list. Your key is stored encrypted and never shown again.
        </DialogDescription>
      </DialogHeader>
      <fieldset className="grid grid-cols-2 gap-2">
        <legend className="mb-1.5 text-[13px] font-medium text-text">Type</legend>
        {(
          [
            ["http", "API key", "A web API that takes a key"],
            ["mcp", "MCP server", "A remote MCP server"],
          ] as const
        ).map(([value, name, hint]) => (
          <label
            key={value}
            className="flex cursor-pointer flex-col rounded-input border border-border px-3 py-2 has-[:checked]:border-primary has-[:checked]:bg-primary-soft has-[:focus-visible]:ring-2 has-[:focus-visible]:ring-primary"
          >
            <span className="flex items-center gap-2 text-[15px] font-medium text-text">
              <input
                type="radio"
                name="custom-kind"
                value={value}
                checked={kind === value}
                disabled={locked && kind !== value}
                onChange={() => setKind(value)}
                className="accent-[var(--primary)]"
              />
              {name}
            </span>
            <span className="text-[13px] text-muted">{hint}</span>
          </label>
        ))}
      </fieldset>
      <Field id="custom-label" label="Name" hint={locked ? "Kept as asked, so this connection answers the request." : undefined}>
        <Input
          id="custom-label"
          value={label}
          maxLength={80}
          autoComplete="off"
          placeholder="For example, Billing"
          readOnly={locked}
          onChange={(e) => setLabel(e.target.value)}
        />
      </Field>
      <Field id="custom-address" label={kind === "http" ? "API address" : "Server address"}>
        <Input
          id="custom-address"
          type="url"
          value={address}
          autoComplete="off"
          placeholder={kind === "http" ? "https://api.example.com/v1" : "https://mcp.example.com/mcp"}
          onChange={(e) => setAddress(e.target.value)}
        />
      </Field>
      {kind === "http" ? (
        <div className="grid gap-4 sm:grid-cols-2">
          <Field id="custom-header" label="Key header (optional)" hint="Defaults to Authorization.">
            <Input id="custom-header" value={authHeader} autoComplete="off" placeholder="Authorization" onChange={(e) => setAuthHeader(e.target.value)} />
          </Field>
          <Field id="custom-prefix" label="Key prefix (optional)" hint="Put before the key; leave empty to send it alone.">
            <Input id="custom-prefix" value={authPrefix} autoComplete="off" onChange={(e) => setAuthPrefix(e.target.value)} />
          </Field>
        </div>
      ) : null}
      <Field id="custom-secret" label={kind === "http" ? "API key" : "Access token (optional)"}>
        <Input id="custom-secret" type="password" value={secret} autoComplete="new-password" onChange={(e) => setSecret(e.target.value)} />
      </Field>
      {error ? (
        <p role="alert" className="text-[13px] text-danger">
          {error}
        </p>
      ) : null}
      <DialogFooter>
        <Button type="button" variant="secondary" disabled={busy} onClick={onClose}>
          Cancel
        </Button>
        <Button type="submit" disabled={busy || !label.trim() || !address.trim()}>
          Add connection
        </Button>
      </DialogFooter>
    </form>
  );
}

export function CustomDialog({
  open,
  onOpenChange,
  onAdded,
  prefill,
}: {
  open: boolean;
  onOpenChange: (open: boolean) => void;
  onAdded: (c: Connection) => void;
  prefill?: CustomPrefill | null;
}) {
  return (
    <Dialog open={open} onOpenChange={onOpenChange}>
      {/* Content unmounts when closed, so each opening starts with an empty form. */}
      <DialogContent className="sm:max-w-lg">
        <CustomForm onAdded={onAdded} onClose={() => onOpenChange(false)} prefill={prefill} />
      </DialogContent>
    </Dialog>
  );
}
