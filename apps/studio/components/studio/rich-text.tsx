import { Fragment, type ReactNode } from "react";

/**
 * Light, safe markdown for assistant messages: paragraphs, `- ` bullet lists
 * and `**bold**`. Text is rendered as React text nodes, never as HTML.
 * With `links` (a long task's report) it also shows `#`–`###` headings and makes
 * http(s) URLs links that open in a new tab.
 */
export function RichText({ text, links = false }: { text: string; links?: boolean }) {
  const blocks: ReactNode[] = [];
  let para: string[] = [];
  let list: string[] = [];
  const inline = (t: string) => inlineText(t, links);
  const flushPara = () => {
    if (para.length) blocks.push(<p key={blocks.length}>{inline(para.join("\n"))}</p>);
    para = [];
  };
  const flushList = () => {
    if (list.length) {
      blocks.push(
        <ul key={blocks.length} className="flex list-disc flex-col gap-1 pl-5 marker:text-muted">
          {list.map((item, i) => (
            <li key={i}>{inline(item)}</li>
          ))}
        </ul>,
      );
    }
    list = [];
  };
  for (const line of text.split("\n")) {
    const heading = links ? /^\s*(#{1,3})\s+(.*)$/.exec(line) : null;
    const bullet = /^\s*[-*]\s+(.*)$/.exec(line);
    if (heading) {
      flushPara();
      flushList();
      const Tag = heading[1].length === 1 ? "h3" : "h4";
      blocks.push(
        <Tag key={blocks.length} className="mt-2 text-[15px] font-semibold text-text first:mt-0">
          {inline(heading[2])}
        </Tag>,
      );
    } else if (bullet) {
      flushPara();
      list.push(bullet[1]);
    } else if (!line.trim()) {
      flushPara();
      flushList();
    } else {
      flushList();
      para.push(line);
    }
  }
  flushPara();
  flushList();
  return <div className="flex flex-col gap-2 whitespace-pre-line">{blocks}</div>;
}

/** `**bold**` spans; an unmatched `**` is dropped rather than shown. */
function inlineText(text: string, links: boolean): ReactNode {
  const parts = text.split(/\*\*(.+?)\*\*/g);
  return parts.map((part, i) =>
    i % 2 ? (
      <strong key={i} className="font-semibold">
        {links ? linked(part) : part}
      </strong>
    ) : (
      <Fragment key={i}>{links ? linked(part.replace(/\*\*/g, "")) : part.replace(/\*\*/g, "")}</Fragment>
    ),
  );
}

const URL_RE = /(https?:\/\/[^\s<>"'()\[\]]+[^\s<>"'()\[\].,;:!?])/g;

/** http(s) URLs as links (never any other scheme); the rest stays text. */
function linked(text: string): ReactNode {
  const parts = text.split(URL_RE);
  return parts.map((part, i) =>
    i % 2 ? (
      <a
        key={i}
        href={part}
        target="_blank"
        rel="noopener noreferrer"
        className="break-all text-primary-ink underline underline-offset-2 hover:no-underline focus-visible:ring-2 focus-visible:ring-primary focus-visible:outline-none"
      >
        {part}
      </a>
    ) : (
      <Fragment key={i}>{part}</Fragment>
    ),
  );
}

/** The text as it reads once rendered: markdown markers removed (for streaming and announcements). */
export function plainText(text: string): string {
  return text.replace(/\*\*/g, "").replace(/^\s*[-*]\s+/gm, "• ");
}
