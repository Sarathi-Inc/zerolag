import type { ReactNode } from "react";
import ReactMarkdown, { type Components } from "react-markdown";
import remarkGfm from "remark-gfm";

/**
 * Safe GitHub-flavoured Markdown for answers. Answers are untrusted (they can
 * quote web pages and tool output): raw HTML shows as literal text (never as elements), only http, https and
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
  const tab = /^mailto:/i.test(href.trim()) ? {} : { target: "_blank" };
  return (
    <a href={href} {...tab} rel="noopener noreferrer" className={LINK_CLASS}>
      {children}
    </a>
  );
}

const cx = (...parts: (string | undefined)[]) => parts.filter(Boolean).join(" ");

type MdNode = {
  type: string;
  value?: string;
  children?: MdNode[];
  data?: { hName?: string; hProperties?: Record<string, unknown> };
};

/** Raw HTML is never rendered: html nodes become plain text, which React escapes. */
function htmlAsText() {
  const walk = (node: MdNode) => {
    if (node.type === "html") node.type = "text";
    node.children?.forEach(walk);
  };
  return (tree: MdNode) => walk(tree);
}

const CITE = /\[(\d{1,3})\]/g;

/** `[n]` in the text, for a source the answer lists, becomes a `cite` element carrying n
 *  (rendered as a numbered chip). Text inside links and code is left alone. */
function citeChips(valid: Set<number>) {
  const split = (value: string): MdNode[] => {
    const out: MdNode[] = [];
    let last = 0;
    for (const m of value.matchAll(CITE)) {
      const n = Number(m[1]);
      if (!valid.has(n)) continue;
      if (m.index > last) out.push({ type: "text", value: value.slice(last, m.index) });
      out.push({
        type: "cite",
        data: { hName: "cite", hProperties: { dataCite: String(n) } },
        children: [{ type: "text", value: String(n) }],
      });
      last = m.index + m[0].length;
    }
    if (!out.length) return [{ type: "text", value }];
    if (last < value.length) out.push({ type: "text", value: value.slice(last) });
    return out;
  };
  const walk = (node: MdNode) => {
    if (!node.children || node.type === "link" || node.type === "linkReference") return;
    node.children = node.children.flatMap((child) => {
      if (child.type === "text" && child.value) return split(child.value);
      walk(child);
      return [child];
    });
  };
  return () => (tree: MdNode) => walk(tree);
}

const CHIP_CLASS =
  "mx-0.5 inline-grid h-[17px] min-w-[18px] place-items-center rounded-[5px] bg-primary-soft px-1 align-[2px] font-mono text-[10.5px] leading-none font-semibold text-primary-ink not-italic no-underline hover:bg-primary hover:text-primary-foreground focus-visible:ring-2 focus-visible:ring-primary focus-visible:outline-none";

const components: Components = {
  p: ({ children }) => <p className="whitespace-pre-line">{children}</p>,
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
  h1: ({ children, className }) => <h3 className={cx("mt-2 text-[17px] font-semibold text-text first:mt-0", className)}>{children}</h3>,
  h2: ({ children, className }) => <h3 className={cx("mt-2 text-[15px] font-semibold text-text first:mt-0", className)}>{children}</h3>,
  h3: ({ children, className }) => <h4 className={cx("mt-2 text-[15px] font-semibold text-text first:mt-0", className)}>{children}</h4>,
  h4: ({ children, className }) => <h5 className={cx("mt-2 text-[15px] font-medium text-text first:mt-0", className)}>{children}</h5>,
  h5: ({ children, className }) => <h5 className={cx("mt-2 text-[15px] font-medium text-text first:mt-0", className)}>{children}</h5>,
  h6: ({ children, className }) => <h5 className={cx("mt-2 text-[15px] font-medium text-text first:mt-0", className)}>{children}</h5>,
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

/** A link whose address isn't allowed: its text, then the address, neither clickable. */
function PlainLink({ href, children }: { href?: string; children?: ReactNode }) {
  const same = typeof children === "string" && children === href;
  return (
    <span>
      {children}
      {href && !same ? <span className="break-all text-muted"> ({href})</span> : null}
    </span>
  );
}

/**
 * With `cite`, `[n]` for each listed source becomes a numbered chip linking to the element
 * with id `${cite.prefix}-${n}` (the source in the answer's list).
 * With `links`, only a link (or image) whose address is exactly one of them stays clickable;
 * any other shows as its text followed by the address, as plain text.
 */
export function Markdown({
  text,
  cite,
  links,
}: {
  text: string;
  cite?: { prefix: string; sources: number[] };
  links?: ReadonlySet<string>;
}) {
  const plugins = cite ? [remarkGfm, htmlAsText, citeChips(new Set(cite.sources))] : [remarkGfm, htmlAsText];
  const base: Components = links
    ? {
        ...components,
        a: ({ href, children }) =>
          href && links.has(href) ? <Link href={href}>{children}</Link> : <PlainLink href={href}>{children}</PlainLink>,
        img: ({ src, alt }) => {
          const label = alt || "image";
          if (typeof src !== "string" || !src) return <span>{label}</span>;
          return links.has(src) ? <Link href={src}>{label}</Link> : <PlainLink href={src}>{label}</PlainLink>;
        },
      }
    : components;
  const parts: Components = cite
    ? {
        ...base,
        cite: (props) => {
          const n = (props as Record<string, unknown>)["data-cite"];
          if (typeof n !== "string") return <cite>{props.children}</cite>;
          return (
            <a href={`#${cite.prefix}-${n}`} aria-label={`Source ${n}`} className={CHIP_CLASS}>
              {n}
            </a>
          );
        },
      }
    : base;
  return (
    <div className="flex flex-col gap-2 text-[15px] break-words text-text [&_:not(pre)>code]:rounded [&_:not(pre)>code]:bg-surface-muted [&_:not(pre)>code]:px-1 [&_:not(pre)>code]:font-mono [&_:not(pre)>code]:text-[13px]">
      <ReactMarkdown remarkPlugins={plugins} urlTransform={safeUrl} components={parts}>
        {text}
      </ReactMarkdown>
    </div>
  );
}
