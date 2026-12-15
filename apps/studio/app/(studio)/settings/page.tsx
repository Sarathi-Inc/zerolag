"use client";

import { useCallback, useEffect, useState, type ReactNode } from "react";
import Link from "next/link";
import { ChevronRight, CloudOff, Copy, Plus } from "lucide-react";
import { toast } from "sonner";
import { errorMessage } from "@/lib/api";
import {
  createToken,
  listTokens,
  revokeToken,
  type ModelToken,
} from "@/lib/data";
import { me } from "@/lib/data/auth";
import { gatewaySnippets, TOKEN_VAR } from "@/lib/gateway";
import { useStudio } from "@/lib/store";
import { PageHeader } from "@/components/studio/page-header";
import { TokenTable } from "@/components/studio/token-table";
import { CodeSnippet } from "@/components/studio/code-snippet";
import { EmptyState } from "@/components/studio/empty-state";
import { FieldError } from "@/components/studio/field-error";
import { useSession } from "@/components/studio/session";
import { TimezoneSetting } from "@/components/studio/employee/timezone-setting";
import { PauseSwitch } from "@/components/studio/self-improvement";
import { Button } from "@/components/ui/button";
import { Input } from "@/components/ui/input";
import { Skeleton } from "@/components/ui/skeleton";
import { Tabs, TabsContent, TabsList, TabsTrigger } from "@/components/ui/tabs";
import {
  Dialog,
  DialogContent,
  DialogDescription,
  DialogFooter,
  DialogHeader,
  DialogTitle,
} from "@/components/ui/dialog";

const NAME_MAX = 60;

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
    <section
      aria-labelledby={id}
      className="rounded-card border border-border bg-surface p-5"
    >
      <div className="flex flex-col gap-3 sm:flex-row sm:items-start sm:justify-between">
        <div>
          <h2 id={id} className="text-xl font-semibold text-text">
            {title}
          </h2>
          {description ? (
            <p className="mt-1 text-[13px] text-muted">{description}</p>
          ) : null}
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
              <DialogTitle className="text-xl font-semibold">
                Copy your token
              </DialogTitle>
              <DialogDescription>
                Copy it now — you won&apos;t see it again. Keep it in the{" "}
                <code className="font-mono">{TOKEN_VAR}</code> environment
                variable. Lost it? Revoke it and create another.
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
              <Button
                variant="secondary"
                aria-label="Copy token"
                onClick={() => void copyText(plaintext, "Token")}
              >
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
              <DialogTitle className="text-xl font-semibold">
                Create a model token
              </DialogTitle>
              <DialogDescription>
                Name it after what will use it, so you can tell your tokens
                apart later.
              </DialogDescription>
            </DialogHeader>
            <div className="grid gap-1.5">
              <label
                htmlFor="token-name"
                className="text-[13px] font-medium text-text"
              >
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
              {error ? (
                <FieldError id="token-name-error">{error}</FieldError>
              ) : null}
            </div>
            <DialogFooter>
              <Button
                type="button"
                variant="secondary"
                onClick={() => change(false)}
              >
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

export default function Page() {
  const { id: userId, email, is_admin } = useSession();
  const fullName = useStudio((s) => s.fullNames[userId]);
  const [tokens, setTokens] = useState<ModelToken[] | null>(null);
  const [failed, setFailed] = useState(false);
  const [creating, setCreating] = useState(false);

  const load = useCallback(() => {
    listTokens().then(
      (t) => {
        setTokens(t);
        setFailed(false);
      },
      () => setFailed(true),
    );
  }, []);

  /** the gateway's public address, from the server (null while it loads) */
  const [gatewayUrl, setGatewayUrl] = useState<string | null>(null);
  useEffect(() => {
    let live = true;
    me().then(
      (m) => live && setGatewayUrl(m.gateway_url ?? null),
      () => undefined,
    );
    return () => {
      live = false;
    };
  }, []);
  const snippets = gatewayUrl ? gatewaySnippets(gatewayUrl) : null;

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
      <PageHeader
        title="Settings"
        description="Your profile, your time zone, self-improvement, and keys for calling Zerolag's models from your own code."
      />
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

        {is_admin ? (
          <Link
            href="/settings/admin"
            className="flex items-center justify-between rounded-card border border-border bg-surface p-5 hover:bg-surface-muted focus-visible:ring-2 focus-visible:ring-primary focus-visible:outline-none"
          >
            <span>
              <span className="block text-xl font-semibold text-text">
                Admin
              </span>
              <span className="mt-1 block text-[13px] text-muted">
                Invites, admins, spending limits and disabled accounts.
              </span>
            </span>
            <ChevronRight className="size-5 text-muted" aria-hidden="true" />
          </Link>
        ) : null}

        <Link
          href="/settings/personal-access"
          className="flex items-center justify-between rounded-card border border-border bg-surface p-5 hover:bg-surface-muted focus-visible:ring-2 focus-visible:ring-primary focus-visible:outline-none"
        >
          <span>
            <span className="block text-xl font-semibold text-text">Personal access</span>
            <span className="mt-1 block text-[13px] text-muted">
              Tokens that let your own AI tools reach your AI employees and Delegate.
            </span>
          </span>
          <ChevronRight className="size-5 text-muted" aria-hidden="true" />
        </Link>

        <Section
          id="timezone-h"
          title="Time zone"
          description="The one time zone for every agent: schedules and dates use it."
        >
          <TimezoneSetting />
        </Section>

        <Section
          id="self-improvement-h"
          title="Self-improvement"
          description="For every agent at once. Each agent's own setting is in its Learning tab."
        >
          <PauseSwitch />
        </Section>

        <Section
          id="developers-h"
          title="For developers"
          description="Call Zerolag's models from your own code. Spend counts toward your daily cap."
        >
          <section aria-labelledby="tokens-h">
            <div className="flex flex-col gap-3 sm:flex-row sm:items-start sm:justify-between">
              <div>
                <h3
                  id="tokens-h"
                  className="text-[15px] font-semibold text-text"
                >
                  Model tokens
                </h3>
                <p className="mt-1 text-[13px] text-muted">
                  Only the start of each token is kept on screen.
                </p>
              </div>
              <Button onClick={() => setCreating(true)} className="self-start">
                <Plus aria-hidden="true" /> Create token
              </Button>
            </div>
            <div className="mt-3">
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
            </div>
          </section>

          <section aria-labelledby="gateway-h" className="mt-8">
            <h3 id="gateway-h" className="text-[15px] font-semibold text-text">
              Use the gateway
            </h3>
            <p className="mt-1 text-[13px] text-muted">
              The gateway speaks the Anthropic Messages API: point any Anthropic
              client at it, with a model token as the key.
            </p>
            <div className="mt-3 flex items-center gap-2 rounded-input border border-border bg-surface-muted px-3 py-2">
              <code className="min-w-0 flex-1 truncate font-mono text-[13px] text-text">
                {gatewayUrl ?? "Loading…"}
              </code>
              <Button
                variant="tertiary"
                size="icon"
                className="size-8"
                aria-label="Copy gateway URL"
                onClick={() => {
                  if (gatewayUrl) void copyText(gatewayUrl, "Gateway URL");
                }}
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
                <CodeSnippet
                  code={snippets?.python ?? ""}
                  language="python"
                  label="Python (anthropic)"
                />
              </TabsContent>
              <TabsContent value="curl">
                <CodeSnippet
                  code={snippets?.curl ?? ""}
                  language="bash"
                  label="curl"
                />
              </TabsContent>
            </Tabs>
          </section>
        </Section>
      </div>
      <CreateTokenDialog
        open={creating}
        onOpenChange={setCreating}
        onCreated={load}
      />
    </div>
  );
}
