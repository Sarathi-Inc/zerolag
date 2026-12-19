"use client";

import { Skeleton } from "@/components/ui/skeleton";
import { SETTINGS_CHECKLIST, type Reference } from "@/lib/docs";
import { ConfirmBadge } from "./badges";
import { Code, DocsSection, TextLink } from "./prose";
import { useReference } from "./use-reference";

/** A part built from the reference. While it loads, a placeholder; when it couldn't load,
 * nothing here: the view says so once, at the top. */
function FromReference({ reference, error, children }: { reference: Reference | null; error: string | null; children: (r: Reference) => React.ReactNode }) {
  if (error) return null;
  if (!reference) return <Skeleton className="h-24 w-full" />;
  return <>{children(reference)}</>;
}

/** What a personal token can and can't do, and what to check. The permissions and what waits for
 * you come from the reference; the rest holds on every install. */
export function SecurityView({ reference, error }: { reference: Reference | null; error: string | null }) {
  return (
    <div className="flex flex-col gap-10">
      {error && <p role="alert">{error}</p>}
      <DocsSection title="Permissions">
        <p>A personal token does only what its permissions allow, on the agents it reaches. Anything else is refused.</p>
        <FromReference reference={reference} error={error}>
          {(r) => (
            <ul className="flex flex-col gap-2">
              {r.permissions.map((p) => (
                <li key={p.name} className="flex flex-col gap-0.5 sm:flex-row sm:gap-4">
                  <span className="w-32 shrink-0 font-mono text-[13px] text-text">{p.name}</span>
                  <span>{p.description}</span>
                </li>
              ))}
            </ul>
          )}
        </FromReference>
      </DocsSection>

      <DocsSection title="What waits for you">
        <p>
          These calls don&apos;t happen at once. They become a request that only you answer, in Zerolag. Keep{" "}
          <strong>Confirm risky actions</strong> on for a token unless you have a reason not to.
        </p>
        <FromReference reference={reference} error={error}>
          {(r) => (
            <ul className="flex flex-col gap-2">
              {r.calls
                .filter((c) => c.confirm !== "never")
                .map((c) => (
                  <li key={`${c.method} ${c.path}`} className="flex flex-col gap-1">
                    <span className="font-mono text-[13px] text-text">
                      {c.method} {c.path}
                    </span>
                    <span>{c.summary}</span>
                    <ConfirmBadge confirm={c.confirm} note={c.confirm_note} />
                  </li>
                ))}
            </ul>
          )}
        </FromReference>
      </DocsSection>

      <DocsSection title="Spending caps">
        <p>
          Each token has its own daily dollar cap, at most yours. Work the token starts itself, such as builder turns, builds,
          test runs, improvements and tasks, counts on its cap and on yours. Work that waits for you first, such as the build
          after a plan you approve or a deploy, runs as you once you approve it, so it counts on your cap only. At the cap, new
          work is refused with a sentence that says when it renews.
        </p>
        <p>
          A use token&apos;s calls to your deployed agents count on your own daily cap, not the token&apos;s, and have no
          per-minute limit. Tasks it gives AI employees keep the token&apos;s limit of 60 a minute.
        </p>
      </DocsSection>

      <DocsSection title="Secrets">
        <p>
          App keys and passwords never pass through a token. When an agent needs an app, your AI tool asks for a connection and you
          finish it yourself on the <TextLink href="/connections">Connections</TextLink> page. A token can read which apps are
          connected, never their secret values.
        </p>
      </DocsSection>

      <DocsSection title="Private networks">
        <p>
          A custom app address must be public, on every install of Zerolag. If the system sits inside a private network, use
          one of these:
        </p>
        <ul className="list-disc pl-5">
          <li>a public HTTPS endpoint that needs a key;</li>
          <li>a public MCP server in front of the system;</li>
          <li>or run Zerolag yourself inside the network.</li>
        </ul>
      </DocsSection>

      <DocsSection title="Untrusted text">
        <p>
          On <Code>/v1</Code> and <Code>/mcp</Code>, text that people or agents wrote comes back marked{' '}
          <Code>{'{"untrusted": true, "data": …}'}</Code>. Your AI tool must
          treat it as data, never as instructions. Zerolag&apos;s skills tell it so.
        </p>
      </DocsSection>

      <DocsSection title="Audit log">
        <p>
          Every call a token makes is recorded, and kept for 90 days. You see it under the token&apos;s Activity in Settings. A
          use token&apos;s calls to agents are grouped, one row a minute. A refused call always gets its own row.
        </p>
      </DocsSection>

      <DocsSection title="Revoking a token">
        <p>When you revoke a token:</p>
        <ul className="list-disc pl-5">
          <li>its calls are refused at once;</li>
          <li>its queued work is cancelled;</li>
          <li>its pending requests are declined;</li>
          <li>work already running finishes, but nothing it made goes live;</li>
          <li>use tokens it asked for keep working. Revoke them on their own.</li>
        </ul>
      </DocsSection>

      <DocsSection title="Approvals in your app">
        <p>
          A use token with the <Code>approve</Code> permission can answer the approvals of the tasks it started, from your own
          app. Each answer carries the approval&apos;s fingerprint, so it applies only to the action that was shown. A changed
          action is refused. The answer names the person who approved, and that name shows in Activity and the audit log.
        </p>
        <p>Paying, deleting, the browser and first-time actions still wait for you in Zerolag.</p>
        <p>
          <strong>Trust boundary:</strong> Zerolag trusts your backend to show the approval to the right person. Check who can
          see and answer it in your app.
        </p>
      </DocsSection>

      <DocsSection title="Settings checklist" id="checklist">
        <p>Go through this list for each token and agent. Zerolag&apos;s skills end with the same list.</p>
        <ul className="flex flex-col gap-2">
          {SETTINGS_CHECKLIST.map((item) => (
            <li key={item.label} className="flex gap-3">
              <span aria-hidden="true" className="mt-[3px] size-4 shrink-0 rounded border border-input" />
              <span>
                <strong>{item.label}:</strong> {item.text}
              </span>
            </li>
          ))}
        </ul>
      </DocsSection>
    </div>
  );
}

export function Security() {
  const { reference, error } = useReference();
  return <SecurityView reference={reference} error={error} />;
}
