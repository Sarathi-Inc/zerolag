import type { ToolName } from "./types";

/** Each built-in tool in the plain words the plan shows (builder/prd.py TOOL_WORDS). */
export const TOOL_WORDS: Record<ToolName, string> = {
  web_search: "Search the web",
  read_page: "Read web pages",
  fetch_json: "Fetch public data",
  calculator: "Calculate exactly",
  datetime_now: "Know today's date and time zones",
};

/** A plan's tools in plain words, in the plan's order; an unknown name is shown as is. */
export function toolWords(tools: readonly ToolName[] | undefined): string[] {
  return (tools ?? []).map((t) => TOOL_WORDS[t] ?? t);
}
