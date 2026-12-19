"use client";

import { Skeleton } from "@/components/ui/skeleton";
import { callsByPermission, type Reference, type ReferenceCall } from "@/lib/docs";
import { ConfirmBadge, PermissionBadge } from "./badges";
import { Code, DocsSection } from "./prose";
import { useReference } from "./use-reference";

function CallRow({ call }: { call: ReferenceCall }) {
  const fields = call.request ? Object.entries(call.request) : [];
  return (
    <li data-call={call.name} className="flex flex-col gap-1.5 border-b border-border py-3 last:border-b-0">
      <div className="flex flex-wrap items-baseline gap-x-3 gap-y-1">
        <span className="w-14 shrink-0 font-mono text-[12px] font-semibold text-text">{call.method}</span>
        <code className="break-all font-mono text-[13px] text-text">{call.path}</code>
      </div>
      {call.summary ? <p className="text-[14px] text-muted">{call.summary}</p> : null}
      <ConfirmBadge confirm={call.confirm} note={call.confirm_note} />
      {fields.length ? (
        <details className="text-[13px]">
          <summary className="cursor-pointer text-muted hover:text-text">Request body</summary>
          <dl className="mt-2 grid grid-cols-[auto_1fr] gap-x-4 gap-y-1 rounded-input bg-surface-muted p-3">
            {fields.map(([field, about]) => (
              <div key={field} className="contents">
                <dt className="font-mono text-text">{field}</dt>
                <dd className="text-muted">{about}</dd>
              </div>
            ))}
          </dl>
        </details>
      ) : null}
    </li>
  );
}

/** The reference: permissions, calls by permission, then the MCP server and its tools. */
export function ApiReferenceView({ reference }: { reference: Reference }) {
  const groups = callsByPermission(reference.calls);
  const tools = callsByPermission(
    reference.mcp_tools.map((t) => ({
      name: t.name,
      method: "",
      path: "",
      permission: t.permission,
      summary: "",
      request: null,
      confirm: "never" as const,
      confirm_note: null,
    })),
  );
  return (
    <div className="flex flex-col gap-10">
      <DocsSection title="Address and token">
        <p>
          Every call goes to <Code>{reference.api_base}</Code> with your personal token:{" "}
          <Code>Authorization: Bearer $ZEROLAG_TOKEN</Code>. A token can do only what its permissions allow, on the agents it
          reaches.
        </p>
      </DocsSection>
      <DocsSection title="Permissions">
        <ul className="flex flex-col gap-2">
          {reference.permissions.map((p) => (
            <li key={p.name} className="flex flex-col gap-0.5 sm:flex-row sm:gap-4">
              <span className="w-32 shrink-0 font-mono text-[13px] text-text">{p.name}</span>
              <span>
                {p.description}
                {p.implies.length ? ` Includes ${p.implies.join(", ")}.` : ""}
                {p.requires.length ? ` Needs ${p.requires.join(", ")}.` : ""}
              </span>
            </li>
          ))}
        </ul>
      </DocsSection>
      <DocsSection title="Calls">
        <p>Calls are grouped by the permission they need. Some wait for you: they become a request you answer in Zerolag.</p>
        {groups.map((g) => (
          <div key={g.label} className="flex flex-col gap-1">
            <h3 className="mt-3">
              <PermissionBadge permission={g.calls[0].permission} />
            </h3>
            <ul className="rounded-card border border-border bg-surface px-4">
              {g.calls.map((c) => (
                <CallRow key={`${c.method} ${c.path}`} call={c} />
              ))}
            </ul>
          </div>
        ))}
      </DocsSection>
      <DocsSection title="MCP">
        <p>
          The MCP server is at <Code>{reference.mcp_url}</Code>, with the same token. Its tools, by the permission they need:
        </p>
        <ul className="flex flex-col gap-2">
          {tools.map((g) => (
            <li key={g.label} className="flex flex-wrap items-center gap-2">
              <PermissionBadge permission={g.calls[0].permission} />
              {g.calls.map((t) => (
                <Code key={t.name}>{t.name}</Code>
              ))}
            </li>
          ))}
        </ul>
      </DocsSection>
    </div>
  );
}

/** Loads the reference and shows it; a plain sentence when it can't load. */
export function ApiReference() {
  const { reference, error } = useReference();
  if (error) return <p className="text-muted">{error}</p>;
  if (!reference) return <Skeleton className="h-64 w-full" />;
  return <ApiReferenceView reference={reference} />;
}
