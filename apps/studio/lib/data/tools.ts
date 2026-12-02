import type { TaskPlan, ToolName } from "./types";

/** Each built-in tool in the plain words the plan shows (builder/prd.py TOOL_WORDS). */
export const TOOL_WORDS: Record<ToolName, string> = {
  web_search: "Search the web",
  read_page: "Read web pages",
  fetch_json: "Fetch public data",
  calculator: "Calculate exactly",
  datetime_now: "Know today's date and time zones",
  knowledge_search: "Search its documents",
};

/** A plan's tools in plain words, in the plan's order; an unknown name is shown as is. */
export function toolWords(tools: readonly ToolName[] | undefined): string[] {
  return (tools ?? []).map((t) => TOOL_WORDS[t] ?? t);
}

/** The plan's long-task settings in plain words. Mirrors `task_words` in
 *  services/zerolag/zerolag/builder/prd.py: keep the strings identical. */
export function taskWords(plan: TaskPlan): string[] {
  const first =
    plan.shape === "research"
      ? "Works on long tasks: research, writes a report"
      : `Works through a list, one item at a time (up to ${plan.itemConcurrency} at once)`;
  const { timeMinutes, toolCalls, costUsd } = plan.limits;
  const words = [
    first,
    `Stops after ${timeMinutes} minutes, ${toolCalls} searches/reads or $${costUsd.toFixed(2)}, whichever comes first`,
    "Tells you when it's done (webhook)",
  ];
  if (plan.summary) words.push("Ends with one short summary of all the items");
  return words;
}
