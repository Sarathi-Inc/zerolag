import { Headset } from "lucide-react";

const endpoints = [
  { kind: "API", path: "/agents/support/v1/runs", note: "Call it from your app" },
  { kind: "MCP", path: "/agents/support/mcp", note: "Plug it into any MCP client" },
  { kind: "A2A", path: "/agents/support/a2a", note: "Let other agents hire it" },
];

/**
 * Decorative companion to the app preview: the same agent, deployed. Its rows light up after the
 * preview's build sequence (see `.zl-step` / `.zl-live` in globals.css).
 */
export function DeployPreview() {
  return (
    <div
      aria-hidden="true"
      inert
      data-testid="deploy-preview"
      className="zl-step relative w-[340px] max-w-full shrink-0 overflow-hidden rounded-[20px] border border-border bg-surface/85 shadow-stage ring-1 ring-white/60 backdrop-blur-xl select-none [--d:1500ms] dark:bg-surface/80 dark:ring-white/5"
    >
      <div className="flex items-center gap-3 border-b border-border px-5 py-4">
        <span className="flex size-9 items-center justify-center rounded-[10px] bg-primary-soft">
          <Headset className="size-[18px] text-primary-ink" />
        </span>
        <div className="min-w-0">
          <p className="text-[15px] font-semibold text-text">Customer support</p>
          <p className="text-[13px] text-muted">Deployed as its own service</p>
        </div>
      </div>
      <ul className="flex flex-col">
        {endpoints.map((e, i) => (
          <li
            key={e.kind}
            className="zl-live flex items-start gap-3 border-b border-border px-5 py-4 last:border-b-0"
            style={{ "--d": `${1900 + i * 280}ms` } as React.CSSProperties}
          >
            <span className="mt-0.5 w-10 shrink-0 rounded-md bg-surface-muted py-0.5 text-center text-[11px] font-semibold text-text">
              {e.kind}
            </span>
            <div className="min-w-0 flex-1">
              <p className="truncate font-mono text-[12.5px] text-text">{e.path}</p>
              <p className="mt-0.5 text-[13px] text-muted">{e.note}</p>
            </div>
            <span className="mt-1.5 size-2 shrink-0 rounded-full bg-success shadow-[0_0_0_3px_color-mix(in_srgb,var(--success)_18%,transparent)]" />
          </li>
        ))}
      </ul>
    </div>
  );
}
