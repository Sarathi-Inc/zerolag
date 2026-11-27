"use client";

import { useEffect, useState, useSyncExternalStore, type ReactNode } from "react";
import { useTheme } from "next-themes";
import { Copy, Plus } from "lucide-react";
import { toast } from "sonner";
import { createToken, listTokens, revokeToken, type ModelToken } from "@/lib/data";
import { useStudio } from "@/lib/store";
import { PageHeader } from "@/components/studio/page-header";
import { TokenTable } from "@/components/studio/token-table";
import { CodeSnippet } from "@/components/studio/code-snippet";
import { Button } from "@/components/ui/button";
import { Input } from "@/components/ui/input";
import { Skeleton } from "@/components/ui/skeleton";
import { RadioGroup, RadioGroupItem } from "@/components/ui/radio-group";
import {
  Dialog,
  DialogContent,
  DialogDescription,
  DialogFooter,
  DialogHeader,
  DialogTitle,
} from "@/components/ui/dialog";

const GATEWAY_URL = "http://localhost:8000/gateway";

function Section({ id, title, description, action, children }: { id: string; title: string; description?: string; action?: ReactNode; children: ReactNode }) {
  return (
    <section aria-labelledby={id} className="rounded-card border border-border bg-surface p-5">
      <div className="flex flex-col gap-3 sm:flex-row sm:items-start sm:justify-between">
        <div>
          <h2 id={id} className="text-xl font-semibold text-text">
            {title}
          </h2>
          {description ? <p className="mt-1 text-[13px] text-muted">{description}</p> : null}
        </div>
        {action}
      </div>
      <div className="mt-4">{children}</div>
    </section>
  );
}

function CreateTokenDialog({ open, onOpenChange }: { open: boolean; onOpenChange: (o: boolean) => void }) {
  const [name, setName] = useState("");
  const [plaintext, setPlaintext] = useState<string | null>(null);
  const [busy, setBusy] = useState(false);

  function change(o: boolean) {
    onOpenChange(o);
    if (!o) {
      setName("");
      setPlaintext(null);
    }
  }

  async function submit(e: React.FormEvent) {
    e.preventDefault();
    if (!name.trim()) return;
    setBusy(true);
    const res = await createToken(name.trim());
    setPlaintext(res.plaintext);
    setBusy(false);
  }

  return (
    <Dialog open={open} onOpenChange={change}>
      <DialogContent className="sm:max-w-md">
        {plaintext ? (
          <>
            <DialogHeader>
              <DialogTitle className="text-xl font-semibold">Token created</DialogTitle>
              <DialogDescription>Copy it now and keep it somewhere safe. You won&apos;t see this again.</DialogDescription>
            </DialogHeader>
            <CodeSnippet code={plaintext} language="text" label="Model token" />
            <DialogFooter>
              <Button onClick={() => change(false)}>Done</Button>
            </DialogFooter>
          </>
        ) : (
          <form onSubmit={submit} className="grid gap-4">
            <DialogHeader>
              <DialogTitle className="text-xl font-semibold">Create token</DialogTitle>
              <DialogDescription>Give it a name so you can recognise it later, for example the machine or tool using it.</DialogDescription>
            </DialogHeader>
            <div className="grid gap-1.5">
              <label htmlFor="token-name" className="text-[13px] font-medium text-text">
                Token name
              </label>
              <Input id="token-name" value={name} onChange={(e) => setName(e.target.value)} placeholder="Laptop" autoComplete="off" />
            </div>
            <DialogFooter>
              <Button type="button" variant="secondary" onClick={() => change(false)}>
                Cancel
              </Button>
              <Button type="submit" disabled={busy || !name.trim()}>
                Create token
              </Button>
            </DialogFooter>
          </form>
        )}
      </DialogContent>
    </Dialog>
  );
}

const THEMES = [
  { value: "light", label: "Light" },
  { value: "dark", label: "Dark" },
  { value: "system", label: "System" },
];

export default function Page() {
  const [tokens, setTokens] = useState<ModelToken[] | null>(null);
  const [creating, setCreating] = useState(false);
  const { theme, setTheme } = useTheme();
  const mounted = useSyncExternalStore(
    () => () => {},
    () => true,
    () => false,
  );
  const stored = useStudio((s) => s.tokens);
  const revoked = useStudio((s) => s.revokedTokens);

  useEffect(() => {
    let live = true;
    listTokens().then((t) => live && setTokens(t));
    return () => {
      live = false;
    };
  }, [stored, revoked]);

  async function copyUrl() {
    try {
      await navigator.clipboard.writeText(GATEWAY_URL);
      toast("Copied");
    } catch {
      toast("Could not copy");
    }
  }

  return (
    <div className="mx-auto w-full max-w-[860px] pt-6 md:pt-8">
      <PageHeader title="Settings" description="Your profile, model tokens and preferences." />
      <div className="mt-6 flex flex-col gap-6">
        <Section id="profile-h" title="Profile">
          <dl className="grid gap-4 sm:grid-cols-2">
            <div>
              <dt className="text-[13px] text-muted">Name</dt>
              <dd className="mt-1 text-[15px] text-text">Aankit Roy</dd>
            </div>
            <div>
              <dt className="text-[13px] text-muted">Email</dt>
              <dd className="mt-1 break-all text-[15px] text-text">aankit@example.com</dd>
            </div>
          </dl>
        </Section>

        <Section
          id="tokens-h"
          title="Model tokens"
          description="Tokens let your own tools call Zerolag models. Only the start of each token is shown."
          action={
            <Button onClick={() => setCreating(true)}>
              <Plus aria-hidden="true" /> Create token
            </Button>
          }
        >
          <p className="mb-3 text-[13px] text-muted">Prototype — sample data, not connected to a live API.</p>
          {tokens ? (
            <TokenTable tokens={tokens} onRevoke={revokeToken} />
          ) : (
            <Skeleton className="h-28 rounded-card" />
          )}
        </Section>

        <Section id="appearance-h" title="Appearance" description="Choose how Studio looks.">
          <RadioGroup
            aria-label="Theme"
            value={mounted ? (theme ?? "system") : ""}
            onValueChange={setTheme}
            className="grid-cols-3 gap-2 sm:max-w-sm"
          >
            {THEMES.map((t) => (
              <label
                key={t.value}
                htmlFor={`theme-${t.value}`}
                className="flex cursor-pointer items-center gap-2 rounded-input border border-border px-3 py-2.5 text-[15px] text-text has-[:focus-visible]:ring-2 has-[:focus-visible]:ring-primary has-data-checked:border-primary has-data-checked:bg-primary-soft"
              >
                <RadioGroupItem id={`theme-${t.value}`} value={t.value} />
                {t.label}
              </label>
            ))}
          </RadioGroup>
        </Section>

        <Section id="api-h" title="API" description="Point OpenAI-compatible or Anthropic-compatible clients at the gateway, with a model token as the key.">
          <div className="flex items-center gap-2 rounded-input border border-border bg-surface-muted px-3 py-2">
            <code className="min-w-0 flex-1 truncate font-mono text-[13px] text-text">{GATEWAY_URL}</code>
            <Button variant="tertiary" size="icon" className="size-8" aria-label="Copy gateway URL" onClick={copyUrl}>
              <Copy aria-hidden="true" />
            </Button>
          </div>
        </Section>
      </div>
      <CreateTokenDialog open={creating} onOpenChange={setCreating} />
    </div>
  );
}
