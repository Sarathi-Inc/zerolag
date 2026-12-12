import { describe, expect, it, vi } from "vitest";

const redirect = vi.fn();
vi.mock("next/navigation", () => ({ redirect: (path: string) => redirect(path) }));

describe("/knowledge/[kbId]", () => {
  it("opens the collection on the Knowledge page", async () => {
    const { default: Page } = await import("@/app/(studio)/knowledge/[kbId]/page");
    await Page({ params: Promise.resolve({ kbId: "kb_1" }) });
    expect(redirect).toHaveBeenCalledWith("/knowledge?kb=kb_1");
  });
});
