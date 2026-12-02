import { describe, expect, it } from "vitest";
import { TOOL_WORDS, toolWords } from "@/lib/data";
import { FIELD_LABEL } from "@/components/studio/project-versions";

describe("toolWords", () => {
  it("names each built-in tool in the plan's plain words", () => {
    expect(TOOL_WORDS).toEqual({
      web_search: "Search the web",
      read_page: "Read web pages",
      fetch_json: "Fetch public data",
      calculator: "Calculate exactly",
      datetime_now: "Know today's date and time zones",
      knowledge_search: "Search its documents",
    });
  });

  it("keeps the plan's order and copes with a plan that has no tools field", () => {
    expect(toolWords(["read_page", "web_search"])).toEqual(["Read web pages", "Search the web"]);
    expect(toolWords(undefined)).toEqual([]);
    expect(toolWords([])).toEqual([]);
  });

  it("falls back to the raw name for a tool this Studio doesn't know yet", () => {
    expect(toolWords(["web_search", "future_tool" as never])).toEqual(["Search the web", "future_tool"]);
  });

  it("names the tools field in version history", () => {
    expect(FIELD_LABEL.tools).toBe("Tools");
  });
});
