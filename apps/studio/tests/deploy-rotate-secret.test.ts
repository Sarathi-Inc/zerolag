import { createElement, type ReactNode } from "react";
import { describe, expect, it, vi } from "vitest";

vi.mock("next/link", () => ({
  default: ({ href, children, ...rest }: { href: string; children: ReactNode }) =>
    createElement("a", { href, ...rest }, children),
}));
vi.mock("sonner", () => ({ toast: () => {} }));

import { ROTATE_SECRET_CONFIRM, ROTATING_SECRET_STATUS } from "@/components/studio/project-deploy";

describe("rotating a task agent's webhook secret", () => {
  it("says the new secret takes effect at once, with no restart", () => {
    expect(ROTATE_SECRET_CONFIRM).toContain("takes effect at once");
    expect(ROTATE_SECRET_CONFIRM).toContain("nothing restarts");
    expect(ROTATE_SECRET_CONFIRM).not.toMatch(/restarts the agent/);
    expect(ROTATE_SECRET_CONFIRM).toContain("update your receiver");
  });
  it("shows no restart while the secret is made", () => {
    expect(ROTATING_SECRET_STATUS).toBe("Making a new webhook secret…");
    expect(ROTATING_SECRET_STATUS).not.toMatch(/restart/i);
  });
});
