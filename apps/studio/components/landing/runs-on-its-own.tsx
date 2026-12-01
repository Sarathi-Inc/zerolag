"use client";

import { useState } from "react";
import { Check, Copy } from "lucide-react";
import { deploySnippets } from "@/components/studio/deploy-snippets";
import { cn } from "@/lib/utils";

/** An example agent on an example host; the snippets are the ones the Deploy page hands out. */
const BASE = "https://zerolag.acme.com/agents/support";
const snippets = deploySnippets("support", {
  rest: `${BASE}/v1/runs`,
  mcp: `${BASE}/mcp`,
  a2aCard: `${BASE}/.well-known/agent-card.json`,
  a2a: `${BASE}/a2a`,
});

const tabs = [
  { id: "api", label: "API", file: "Terminal", code: snippets.rest },
  { id: "mcp", label: "MCP", file: "mcp.json", code: snippets.mcp },
  { id: "a2a", label: "A2A", file: "Terminal", code: snippets.a2aCard },
] as const;

const points = [
  "Real code, built from your conversation and deployed as its own service.",
  "Download the package and run it on your own machines.",
  "Every run and tool call shows up in the agent's activity.",
];

/** Tiny highlighter: strings, flags and the leading command. Enough for three fixed snippets. */
function Highlighted({ code }: { code: string }) {
  const parts = code.split(/("[^"\n]*"|'[^'\n]*'|\s-[A-Za-z]\b|^curl\b)/gm);
  return (
    <>
      {parts.map((p, i) =>
        /^["']/.test(p) ? (
          <span key={i} className="text-[#c9bfff]">{p}</span>
        ) : /^\s-[A-Za-z]$/.test(p) ? (
          <span key={i} className="text-[#7fd6b0]">{p}</span>
        ) : p === "curl" ? (
          <span key={i} className="text-white">{p}</span>
        ) : (
          <span key={i}>{p}</span>
        ),
      )}
    </>
  );
}

export function RunsOnItsOwn() {
  const [active, setActive] = useState<(typeof tabs)[number]["id"]>("api");
  const [copied, setCopied] = useState(false);
  const tab = tabs.find((t) => t.id === active)!;

  async function copy() {
    try {
      await navigator.clipboard.writeText(tab.code);
      setCopied(true);
      setTimeout(() => setCopied(false), 1600);
    } catch {
      setCopied(false);
    }
  }

  return (
    <section id="own" aria-labelledby="own-title" className="mx-auto w-full max-w-[1200px] scroll-mt-24 px-4 py-24 md:px-6 lg:px-8">
      <div className="grid items-center gap-12 lg:grid-cols-[minmax(0,0.9fr)_minmax(0,1.1fr)] lg:gap-16">
        <div>
          <h2 id="own-title" className="font-serif text-[36px] leading-[1.06] tracking-[-0.025em] text-text md:text-[48px]">
            It runs on its own
          </h2>
          <p className="mt-5 max-w-[460px] text-[17px] leading-7 text-muted">
            Each AI employee answers over an API, plugs into any MCP client, and works with other agents over A2A, using
            the same snippets the Deploy page gives you.
          </p>
          <ul className="mt-8 flex flex-col gap-4">
            {points.map((p) => (
              <li key={p} className="flex gap-3 text-[15px] text-text">
                <span className="mt-0.5 flex size-5 shrink-0 items-center justify-center rounded-full bg-primary-soft">
                  <Check className="size-3 text-primary-ink" strokeWidth={3} aria-hidden="true" />
                </span>
                {p}
              </li>
            ))}
          </ul>
        </div>

        <div className="zl-grain overflow-hidden rounded-[20px] bg-deep shadow-stage ring-1 ring-white/10">
          <div className="flex items-center justify-between gap-3 border-b border-white/10 px-4 py-3">
            <div role="tablist" aria-label="Ways to call it" className="flex gap-1 rounded-full bg-white/5 p-1">
              {tabs.map((t) => (
                <button
                  key={t.id}
                  role="tab"
                  type="button"
                  id={`own-tab-${t.id}`}
                  aria-selected={active === t.id}
                  aria-controls="own-panel"
                  onClick={() => setActive(t.id)}
                  className={cn(
                    "h-7 rounded-full px-3.5 text-[13px] font-medium transition-colors outline-none focus-visible:ring-2 focus-visible:ring-[#c9bfff]",
                    active === t.id ? "bg-white text-deep" : "text-deep-muted hover:text-white",
                  )}
                >
                  {t.label}
                </button>
              ))}
            </div>
            <span className="hidden text-[12px] text-deep-muted sm:block">{tab.file}</span>
            <button
              type="button"
              onClick={copy}
              aria-label={copied ? "Copied" : "Copy code"}
              className="flex size-8 items-center justify-center rounded-full text-deep-muted transition-colors outline-none hover:bg-white/10 hover:text-white focus-visible:ring-2 focus-visible:ring-[#c9bfff]"
            >
              {copied ? <Check className="size-4" aria-hidden="true" /> : <Copy className="size-4" aria-hidden="true" />}
            </button>
          </div>
          <pre
            id="own-panel"
            role="tabpanel"
            aria-labelledby={`own-tab-${tab.id}`}
            tabIndex={0}
            className="min-h-[300px] overflow-x-auto px-4 py-5 font-mono text-[13px] leading-[1.75] text-[#e4e0fb] outline-none focus-visible:ring-2 focus-visible:ring-[#c9bfff] focus-visible:ring-inset"
          >
            <code key={tab.id} className="zl-step block">
              {tab.code.split("\n").map((line, i) => (
                <span key={i} className="flex">
                  <span aria-hidden="true" className="mr-5 w-5 shrink-0 text-right text-white/25 select-none">
                    {i + 1}
                  </span>
                  <span className="whitespace-pre">
                    <Highlighted code={line} />
                  </span>
                </span>
              ))}
            </code>
          </pre>
        </div>
      </div>
    </section>
  );
}
