import type { ReactNode } from "react";
import ReactMarkdown, { type Components } from "react-markdown";
import remarkGfm from "remark-gfm";

/**
 * Safe GitHub-flavoured Markdown for answers. Answers are untrusted (they can
 * quote web pages and tool output): raw HTML is skipped, only http, https and
 * mailto links survive, and images never load (they show as a link).
 */

const SAFE_URL = /^(https?:|mailto:)/i;

function safeUrl(url: string): string {
  return SAFE_URL.test(url.trim()) ? url : "";
}

const LINK_CLASS =
  "break-all text-primary-ink underline underline-offset-2 hover:no-underline focus-visible:ring-2 focus-visible:ring-primary focus-visible:outline-none";

function Link({ href, children }: { href?: string; children?: ReactNode }) {
  if (!href) return <span>{children}</span>;
  return (
    <a href={href} target="_blank" rel="noopener noreferrer" className={LINK_CLASS}>
      {children}
    </a>
  );
}

const components: Components = {
  a: ({ href, children }) => <Link href={href}>{children}</Link>,
  img: ({ src, alt }) => {
    const label = alt || "image";
    return typeof src === "string" && src ? <Link href={src}>{label}</Link> : <span>{label}</span>;
  },
  table: ({ children }) => (
    <div className="overflow-x-auto">
      <table className="w-full border-collapse text-left text-[14px]">{children}</table>
    </div>
  ),
  th: ({ children }) => <th className="border border-border bg-surface-muted px-3 py-1.5 font-semibold">{children}</th>,
  td: ({ children }) => <td className="border border-border px-3 py-1.5 align-top">{children}</td>,
  pre: ({ children }) => (
    <pre className="overflow-x-auto rounded-input bg-surface-muted p-3 font-mono text-[13px] leading-5 whitespace-pre">
      {children}
    </pre>
  ),
  code: ({ children, className }) => <code className={className}>{children}</code>,
  h1: ({ children }) => <h3 className="mt-2 text-[17px] font-semibold text-text first:mt-0">{children}</h3>,
  h2: ({ children }) => <h3 className="mt-2 text-[15px] font-semibold text-text first:mt-0">{children}</h3>,
  h3: ({ children }) => <h4 className="mt-2 text-[15px] font-semibold text-text first:mt-0">{children}</h4>,
  h4: ({ children }) => <h5 className="mt-2 text-[15px] font-medium text-text first:mt-0">{children}</h5>,
  h5: ({ children }) => <h5 className="mt-2 text-[15px] font-medium text-text first:mt-0">{children}</h5>,
  h6: ({ children }) => <h5 className="mt-2 text-[15px] font-medium text-text first:mt-0">{children}</h5>,
  ul: ({ children }) => (
    <ul className="flex list-disc flex-col gap-1 pl-5 marker:text-muted">{children}</ul>
  ),
  ol: ({ children }) => (
    <ol className="flex list-decimal flex-col gap-1 pl-5 marker:text-muted">{children}</ol>
  ),
  blockquote: ({ children }) => (
    <blockquote className="flex flex-col gap-2 border-l-2 border-border pl-3 text-muted">{children}</blockquote>
  ),
  hr: () => <hr className="border-border" />,
};

export function Markdown({ text }: { text: string }) {
  return (
    <div className="flex flex-col gap-2 text-[15px] break-words text-text [&_:not(pre)>code]:rounded [&_:not(pre)>code]:bg-surface-muted [&_:not(pre)>code]:px-1 [&_:not(pre)>code]:font-mono [&_:not(pre)>code]:text-[13px]">
      <ReactMarkdown remarkPlugins={[remarkGfm]} skipHtml urlTransform={safeUrl} components={components}>
        {text}
      </ReactMarkdown>
    </div>
  );
}
