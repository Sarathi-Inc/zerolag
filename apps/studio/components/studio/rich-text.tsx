import { Markdown } from "./markdown";

/** Answers as safe Markdown. `links` is kept for callers; links are always on. */
export function RichText({ text }: { text: string; links?: boolean }) {
  return <Markdown text={text} />;
}

/** The text as it reads once rendered: markdown markers removed (for streaming and announcements). */
export function plainText(text: string): string {
  return text
    .replace(/\*\*/g, "")
    .replace(/^\s*#{1,6}\s+/gm, "")
    .replace(/`/g, "")
    .replace(/\[([^\]]*)\]\([^)]*\)/g, "$1")
    .replace(/^\s*[-*]\s+/gm, "• ");
}
