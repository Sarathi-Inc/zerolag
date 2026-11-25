import { describe, expect, it } from "vitest";
import { fileProperties, sizeText, uploadAndScan, withFiles, type FileView } from "../lib/files";
import { sampleInput } from "../lib/sample";

const CONTRACT = {
  type: "object",
  properties: {
    note: { type: "string" },
    invoice: { type: "object", format: "file", "x-media-types": ["application/pdf"] },
    photos: { type: "array", items: { type: "object", format: "file", contentMediaType: "image/png" } },
    anything: { type: "object", format: "file" },
  },
};

const view = (file_id: string, state: FileView["state"] = "clean"): FileView => ({
  file_id,
  name: "invoice.pdf",
  media_type: "application/pdf",
  size: 10,
  state,
});

describe("files in a run's input", () => {
  it("finds the contract's file properties, with the types each takes", () => {
    expect(fileProperties(CONTRACT)).toEqual([
      { name: "invoice", many: false, accept: "application/pdf" },
      { name: "photos", many: true, accept: "image/png" },
      { name: "anything", many: false, accept: undefined },
    ]);
  });

  it("leaves files out of the starting input: they're picked, not typed", () => {
    expect(sampleInput(CONTRACT)).toEqual({ note: "" });
  });

  it("sets a property to its files' references, and clears it", () => {
    const [invoice, photos] = fileProperties(CONTRACT);
    let input: Record<string, unknown> = { note: "hi" };
    input = withFiles(input, invoice, [view("fil_1")]);
    input = withFiles(input, photos, [view("fil_2"), view("fil_3")]);
    expect(input).toEqual({
      note: "hi",
      invoice: { file_id: "fil_1" },
      photos: [{ file_id: "fil_2" }, { file_id: "fil_3" }],
    });
    expect(withFiles(input, invoice, [])).not.toHaveProperty("invoice");
  });

  it("uploads, then waits for the scan", async () => {
    const seen: string[] = [];
    const states: FileView["state"][] = ["scanning", "clean"];
    const api = {
      upload: async <T>(path: string, _data: Blob, type: string) => {
        seen.push(`POST ${path} ${type}`);
        return view("fil_1", "scanning") as T;
      },
      get: async <T>(path: string) => {
        seen.push(`GET ${path}`);
        return view("fil_1", states.shift()) as T;
      },
    };
    const file = new File(["%PDF-1.7"], "my invoice.pdf", { type: "application/pdf" });
    const done = await uploadAndScan(api, file, { wait: async () => {} });
    expect(done.state).toBe("clean");
    expect(seen).toEqual([
      "POST /v1/files?filename=my%20invoice.pdf application/pdf",
      "GET /v1/files/fil_1",
      "GET /v1/files/fil_1",
    ]);
  });

  it("says sizes as people read them", () => {
    expect([sizeText(512), sizeText(20_480), sizeText(3_145_728)]).toEqual(["512 B", "20 KB", "3.0 MB"]);
  });
});
