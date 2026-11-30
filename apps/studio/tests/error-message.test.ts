import { afterEach, describe, expect, it, vi } from "vitest";
import { api, ApiError, errorMessage } from "@/lib/api";

const FALLBACK = "Something went wrong — try again.";

function respond(status: number, statusText: string, body: string, type = "text/plain") {
  vi.stubGlobal(
    "fetch",
    vi.fn(async () => new Response(body, { status, statusText, headers: { "Content-Type": type } })),
  );
}

async function failure(): Promise<unknown> {
  try {
    await api("/api/x");
  } catch (e) {
    return e;
  }
  throw new Error("expected a failure");
}

describe("errorMessage", () => {
  afterEach(() => vi.unstubAllGlobals());

  it("a bare 500 gets the plain fallback, never 'Internal Server Error'", async () => {
    respond(500, "Internal Server Error", "Internal Server Error");
    const e = await failure();
    expect(e).toBeInstanceOf(ApiError);
    expect(errorMessage(e)).toBe(FALLBACK);
    expect(errorMessage(e, "Couldn't start the task.")).toBe("Couldn't start the task.");
  });

  it("a 5xx with the API's own sentence keeps it", async () => {
    respond(502, "Bad Gateway", JSON.stringify({ detail: "Your agent didn't start." }), "application/json");
    expect(errorMessage(await failure())).toBe("Your agent didn't start.");
  });

  it("4xx details are kept, even a bare reason phrase", async () => {
    respond(409, "Conflict", JSON.stringify({ detail: "A task is already running." }), "application/json");
    expect(errorMessage(await failure())).toBe("A task is already running.");
    respond(404, "Not Found", "nope");
    expect(errorMessage(await failure())).toBe("Not Found");
  });

  it("anything that isn't an ApiError gets the fallback", () => {
    expect(errorMessage(new Error("boom"))).toBe(FALLBACK);
  });
});
