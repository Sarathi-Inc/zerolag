import type { ComponentProps } from "react";

export const GITHUB_URL = "https://github.com/Sarathi-Inc/zerolag";
export const CHITTANSH_URL = "https://chittansh.com";
export const BOOK_A_CALL_URL = "https://cal.com/sirisha-pudota/intro";

/** A link that leaves Zerolag: always a new tab, never passing the opener or referrer. */
export function ExternalLink(props: Omit<ComponentProps<"a">, "target" | "rel">) {
  return <a {...props} target="_blank" rel="noopener noreferrer" />;
}
