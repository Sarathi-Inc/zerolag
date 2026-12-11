import { describe, expect, it } from "vitest";
import { ApiError } from "@/lib/api";
import { AUTH_ERRORS, authMessage } from "@/lib/data/auth";

describe("authMessage", () => {
  it("a 403 on sign-up says it is by invitation only", () => {
    expect(authMessage(new ApiError(403, "Sign-up is by invitation only."))).toBe(
      "Sign-up is by invitation only.",
    );
    expect(AUTH_ERRORS.inviteOnly).toBe("Sign-up is by invitation only.");
  });
});
