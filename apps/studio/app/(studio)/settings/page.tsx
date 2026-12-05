"use client";

import { useCallback, useEffect, useState, useSyncExternalStore, type ReactNode } from "react";
import { useTheme } from "next-themes";
import { CloudOff, Copy, Plus } from "lucide-react";
import { toast } from "sonner";
import { errorMessage } from "@/lib/api";
import { createToken, listTokens, revokeToken, type ModelToken } from "@/lib/data";
import { useStudio } from "@/lib/store";
import { PageHeader } from "@/components/studio/page-header";
import { TokenTable } from "@/components/studio/token-table";
import { CodeSnippet } from "@/components/studio/code-snippet";
import { EmptyState } from "@/components/studio/empty-state";
import { FieldError } from "@/components/studio/field-error";
import { useSession } from "@/components/studio/session";
import { TimezoneSetting } from "@/components/studio/employee/timezone-setting";
import { Button } from "@/components/ui/button";
import { Input } from "@/components/ui/input";
import { Skeleton } from "@/components/ui/skeleton";
import { RadioGroup, RadioGroupItem } from "@/components/ui/radio-group";
import { Tabs, TabsContent, TabsList, TabsTrigger } from "@/components/ui/tabs";
import {
  Dialog,
  DialogContent,
  DialogDescription,
  DialogFooter,
  DialogHeader,
  DialogTitle,
} from "@/components/ui/dialog";

const GATEWAY_URL = "http://localhost:8000/gateway";
/** Snippets name the token by this environment variable; the token itself is never in them. */
const TOKEN_VAR = "ZEROLAG_TOKEN";
const NAME_MAX = 60;

const SNIPPETS = {
  python: [
    "import os",
    "from anthropic import Anthropic",
    "",
    "client = Anthropic(",
    `    base_url="${GATEWAY_URL}",`,
    `    api_key=os.environ["${TOKEN_VAR}"],`,
    ")",
    "reply = client.messages.create(",
    '    model="claude-sonnet-5-5",',
    "    max_tokens=512,",
    '    messages=[{"role": "user", "content": "Hello"}],',
    ")",
    "print(reply.content[0].text)",
  ].join("\n"),
  curl: [
    `curl ${GATEWAY_URL}/v1/messages \\`,
    `  -H "x-api-key: $${TOKEN_VAR}" \\`,
    '  -H "anthropic-version: 2023-06-01" \\',
    '  -H "Content-Type: application/json" \\',
    `  -d '{"model": "claude-sonnet-5-5", "max_tokens": 512, "messages": [{"role": "user", "content": "Hello"}]}'`,
  ].join("\n"),
};

async function copyText(text: string, what: string) {
  try {
    await navigator.clipboard.writeText(text);
    toast(`${what} copied`);
  } catch {
    toast("Could not copy — select it and copy by hand.");
  }
}

function Section({
  id,
  title,
  description,
  action,
  children,
}: {
  id: string;
  title: string;
  description?: ReactNode;
  action?: ReactNode;
  children: ReactNode;
}) {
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

function CreateTokenDialog({
  open,
  onOpenChange,
  onCreated,
}: {
  open: boolean;
  onOpenChange: (o: boolean) => void;
  onCreated: () => void;
}) {
  const [name, setName] = useState("");
  const [plaintext, setPlaintext] = useState<string | null>(null);
  const [busy, setBusy] = useState(false);
  const [error, setError] = useState<string | null>(null);

  function change(o: boolean) {
    onOpenChange(o);
    if (!o) {
      setName("");
      setPlaintext(null);
      setError(null);
    }
  }

  async function submit(e: React.FormEvent) {
    e.preventDefault();
    if (!name.trim() || busy) return;
    setBusy(true);
    setError(null);
    try {
      const res = await createToken(name.trim());
      setPlaintext(res.plaintext);
      onCreated();
    } catch (err) {
      setError(errorMessage(err, "Couldn't create the token — try again."));
    } finally {
      setBusy(false);
    }
  }

  return (
    <Dialog open={open} onOpenChange={change}>
      <DialogContent
        className="sm:max-w-lg"
        showCloseButton={!plaintext}
        // the token is shown once: only "Done" closes it, so it isn't lost to a stray click
        onInteractOutside={(e) => plaintext && e.preventDefault()}
        onEscapeKeyDown={(e) => plaintext && e.preventDefault()}
      >
        {plaintext ? (
          <>
            <DialogHeader>
              <DialogTitle className="text-xl font-semibold">Copy your token</DialogTitle>
              <DialogDescription>
                Copy it now — you won&apos;t see it again. Keep it in the <code className="font-mono">{TOKEN_VAR}</code>{" "}
                environment variable. Lost it? Revoke it and create another.
              </DialogDescription>
            </DialogHeader>
            <div className="flex gap-2">
              <Input
                readOnly
                aria-label="Model token"
                value={plaintext}
                className="font-mono text-[13px]"
                onFocus={(e) => e.currentTarget.select()}
              />
              <Button variant="secondary" aria-label="Copy token" onClick={() => void copyText(plaintext, "Token")}>
                <Copy aria-hidden="true" /> Copy
              </Button>
            </div>
            <DialogFooter>
              <Button onClick={() => change(false)}>Done</Button>
            </DialogFooter>
          </>
        ) : (
          <form onSubmit={submit} className="grid gap-4">
            <DialogHeader>
              <DialogTitle className="text-xl font-semibold">Create a model token</DialogTitle>
              <DialogDescription>Name it after what will use it, so you can tell your tokens apart later.</DialogDescription>
            </DialogHeader>
            <div className="grid gap-1.5">
              <label htmlFor="token-name" className="text-[13px] font-medium text-text">
                Token name
              </label>
              <Input
                id="token-name"
                value={name}
                maxLength={NAME_MAX}
                onChange={(e) => {
                  setName(e.target.value);
                  setError(null);
                }}
                placeholder="My laptop"
                autoComplete="off"
                aria-invalid={!!error}
                aria-describedby={error ? "token-name-error" : undefined}
              />
              {error ? <FieldError id="token-name-error">{error}</FieldError> : null}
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
  const { id: userId, email } = useSession();
  const fullName = useStudio((s) => s.fullNames[userId]);
  const [tokens, setTokens] = useState<ModelToken[] | null>(null);
  const [failed, setFailed] = useState(false);
  const [creating, setCreating] = useState(false);
  const { theme, setTheme } = useTheme();
  const mounted = useSyncExternalStore(
    () => () => {},
    () => true,
    () => false,
  );

  const load = useCallback(() => {
    listTokens().then(
      (t) => {
        setTokens(t);
        setFailed(false);
      },
      () => setFailed(true),
    );
  }, []);

  useEffect(() => {
    let live = true;
    listTokens().then(
      (t) => live && setTokens(t),
      () => live && setFailed(true),
    );
    return () => {
      live = false;
    };
  }, []);

  async function revoke(t: ModelToken) {
    try {
      await revokeToken(t.id);
      setTokens((all) => all?.filter((x) => x.id !== t.id) ?? null);
      toast(`${t.name} revoked`);
    } catch (e) {
      toast(errorMessage(e, "Couldn't revoke the token — try again."));
    }
  }

  return (
    <div className="mx-auto w-full max-w-[860px] pt-6 md:pt-8">
      <PageHeader title="Settings" description="Your profile, model tokens and preferences." />
      <div className="mt-6 flex flex-col gap-6">
        <Section id="profile-h" title="Profile">
          <dl className="grid gap-4 sm:grid-cols-2">
            {fullName ? (
              <div>
                <dt className="text-[13px] text-muted">Name</dt>
                <dd className="mt-1 text-[15px] text-text">{fullName}</dd>
              </div>
            ) : null}
            <div>
              <dt className="text-[13px] text-muted">Email</dt>
              <dd className="mt-1 break-all text-[15px] text-text">{email}</dd>
            </div>
          </dl>
        </Section>

        <Section id="timezone-h" title="Time zone" description="Used for your AI employees' schedules.">
          <TimezoneSetting />
        </Section>

        <Section
          id="tokens-h"
          title="Model tokens"
          description="Call Zerolag's models from your own code. Spend counts toward your daily cap; only the start of each token is kept on screen."
          action={
            <Button onClick={() => setCreating(true)} className="self-start">
              <Plus aria-hidden="true" /> Create token
            </Button>
          }
        >
          {failed ? (
            <EmptyState
              icon={CloudOff}
              title="Can't load your tokens"
              body="Check your connection and try again."
              action={<Button onClick={load}>Retry</Button>}
            />
          ) : tokens ? (
            <TokenTable tokens={tokens} onRevoke={revoke} />
          ) : (
            <Skeleton className="h-28 rounded-card" />
          )}
        </Section>

        <Section
          id="gateway-h"
          title="Use the gateway"
          description="The gateway speaks the Anthropic Messages API: point any Anthropic client at it, with a model token as the key."
        >
          <div className="flex items-center gap-2 rounded-input border border-border bg-surface-muted px-3 py-2">
            <code className="min-w-0 flex-1 truncate font-mono text-[13px] text-text">{GATEWAY_URL}</code>
            <Button
              variant="tertiary"
              size="icon"
              className="size-8"
              aria-label="Copy gateway URL"
              onClick={() => void copyText(GATEWAY_URL, "Gateway URL")}
            >
              <Copy aria-hidden="true" />
            </Button>
          </div>
          <Tabs defaultValue="python" className="mt-4 gap-4">
            <TabsList className="h-10 w-full sm:w-fit">
              <TabsTrigger value="python" className="sm:px-6">
                Python
              </TabsTrigger>
              <TabsTrigger value="curl" className="sm:px-6">
                curl
              </TabsTrigger>
            </TabsList>
            <TabsContent value="python">
              <CodeSnippet code={SNIPPETS.python} language="python" label="Python (anthropic)" />
            </TabsContent>
            <TabsContent value="curl">
              <CodeSnippet code={SNIPPETS.curl} language="bash" label="curl" />
            </TabsContent>
          </Tabs>
        </Section>

        <Section id="appearance-h" title="Appearance" description="Choose how Zerolag looks.">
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
      </div>
      <CreateTokenDialog open={creating} onOpenChange={setCreating} onCreated={load} />
    </div>
  );
}
