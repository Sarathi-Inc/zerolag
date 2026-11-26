"use client";

import { Check, Copy } from "lucide-react";
import { useState, type ReactNode } from "react";
import { cls } from "./cls";

/** YAML, JSON or text, in the monospace face, with a copy button. `children` overrides how it's
 *  drawn (a diff's marked lines); `code` is still what gets copied. */
export function CodeBlock({
  code,
  language,
  wrap = false,
  label,
  children,
}: {
  code: string;
  language: "yaml" | "json" | "text";
  wrap?: boolean;
  label?: string;
  children?: ReactNode;
}) {
  const [copied, setCopied] = useState(false);
  const copy = async () => {
    try {
      await navigator.clipboard.writeText(code);
      setCopied(true);
      setTimeout(() => setCopied(false), 2000);
    } catch {
      setCopied(false);
    }
  };
  return (
    <div className="code" data-language={language}>
      <button type="button" className="code-copy" onClick={copy} aria-label={copied ? "Copied" : `Copy ${label ?? "this"}`}>
        {copied ? <Check size={14} aria-hidden="true" /> : <Copy size={14} aria-hidden="true" />}
        <span>{copied ? "Copied" : "Copy"}</span>
      </button>
      <pre className={cls("code-pre", wrap && "code-wrap")} aria-label={label} tabIndex={0}>
        {children ?? code}
      </pre>
    </div>
  );
}
