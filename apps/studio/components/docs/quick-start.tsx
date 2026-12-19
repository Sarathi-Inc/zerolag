"use client";

import { Copy } from "lucide-react";
import { toast } from "sonner";
import { Button } from "@/components/ui/button";
import { Skeleton } from "@/components/ui/skeleton";
import { copyLink } from "@/lib/docs";
import { Code, TextLink } from "./prose";
import { useReference } from "./use-reference";

export const QUICK_PERMISSIONS = ["read", "build", "deploy", "admin", "use"];

/** The two lines to run before starting the AI tool. The token is a placeholder, never real. */
export function envLines(apiBase: string): string {
  return [
    `export ZEROLAG_API=${apiBase}`,
    "export ZEROLAG_TOKEN=zlp_…   # paste your token; never commit it",
  ].join("\n");
}

/** The first message to give the AI tool, with this Zerolag's skill links. */
export function firstMessage(skillUrls: string[]): string {
  return [
    "You can use Zerolag through its API at $ZEROLAG_API with the token in $ZEROLAG_TOKEN.",
    "Read these skills first and follow them:",
    ...skillUrls.map((u) => `- ${u}`),
    "",
    "Then: <say what you want, for example: Build an AI employee that answers our support",
    "inbox and asks me before it sends anything.>",
  ].join("\n");
}

async function copy(text: string) {
  toast((await copyLink(text)) ? "Copied" : "Couldn't copy it. Select it and copy it yourself.");
}

function Block({ label, text }: { label: string; text: string }) {
  return (
    <div className="flex flex-col gap-2">
      <pre
        aria-label={label}
        className="overflow-x-auto rounded-input border border-border bg-surface-muted p-4 font-mono text-[13px] leading-relaxed text-text"
      >
        {text}
      </pre>
      <div>
        <Button variant="secondary" size="sm" aria-label={`Copy ${label.toLowerCase()}`} onClick={() => void copy(text)}>
          <Copy aria-hidden="true" /> Copy
        </Button>
      </div>
    </div>
  );
}

export function QuickStartView({ apiBase, skillUrls }: { apiBase: string; skillUrls: string[] }) {
  return (
    <>
      <ol className="list-decimal pl-5">
        <li>
          Make a token in <TextLink href="/settings/personal-access">Settings, Personal access</TextLink>. To build and run
          agents, pick {QUICK_PERMISSIONS.map((p, i) => (
            <span key={p}>
              {i > 0 ? (i === QUICK_PERMISSIONS.length - 1 ? " and " : ", ") : null}
              <Code>{p}</Code>
            </span>
          ))}
          . Add <Code>approve</Code> only if your own app will answer approvals. Keep Confirm risky actions on. The token is
          shown once.
        </li>
        <li>In the terminal where you start your AI tool, such as Claude Code, run:</li>
      </ol>
      <Block label="Environment" text={envLines(apiBase)} />
      <ol className="list-decimal pl-5" start={3}>
        <li>
          Start your AI tool there and give it this first message, with what you want at the end. The token stays in your
          shell; never paste it into the message.
        </li>
      </ol>
      <Block label="First message" text={firstMessage(skillUrls)} />
      <p>
        It asks you before it approves a plan, and anything risky, like deploying, waits for you in Zerolag on the{" "}
        <TextLink href="/approvals">Approvals</TextLink> page. To set up a whole firm at once, ask it to start with the
        company setup skill.
      </p>
    </>
  );
}

export function QuickStart() {
  const { reference, error } = useReference();
  if (error) return <p className="text-muted">{error}</p>;
  if (!reference) return <Skeleton className="h-48 w-full" />;
  return <QuickStartView apiBase={reference.api_base} skillUrls={reference.skills.map((s) => s.url)} />;
}
