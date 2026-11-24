import { describe, expect, it } from "vitest";
import { byAgent, mediaType, processing, versionText, type DocVersion, type Memory } from "@/lib/memory";

const m = (agent: string, id: string) => ({ agent_id: agent, id }) as Memory;
const v = (over: Partial<DocVersion>) => ({ status: "ready", chunks: 3, quarantined: false, error: null, ...over }) as DocVersion;

describe("byAgent", () => {
  it("groups memories by agent, in order", () => {
    expect(byAgent([m("b", "1"), m("a", "2"), m("b", "3")]).map(([a, ms]) => [a, ms.length])).toEqual([
      ["a", 1],
      ["b", 2],
    ]);
  });
});

describe("versionText", () => {
  it("says where ingestion is", () => {
    expect(versionText(v({}))).toBe("Ready (3 passages)");
    expect(versionText(v({ status: "parsing" }))).toBe("Processing…");
    expect(versionText(v({ status: "failed", quarantined: true, error: { detail: "malware found" } }))).toBe(
      "Refused: malware found",
    );
    expect(versionText(v({ status: "failed", error: null }))).toBe("Failed: it couldn't be read");
  });
  it("knows when to look again", () => {
    expect(processing(v({ status: "embedding" }))).toBe(true);
    expect(processing(v({ status: "ready" }))).toBe(false);
  });
});

describe("mediaType", () => {
  it("uses the browser's type, or the extension", () => {
    expect(mediaType({ name: "a.pdf", type: "application/pdf" })).toBe("application/pdf");
    expect(mediaType({ name: "notes.MD", type: "" })).toBe("text/markdown");
    expect(mediaType({ name: "x.exe", type: "" })).toBe("application/octet-stream");
  });
});
