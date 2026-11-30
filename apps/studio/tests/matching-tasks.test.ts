import { describe, expect, it, vi } from "vitest";
import { listMatchingTasks, MAX_FILTER_PAGES, type Task, type TasksPage } from "@/lib/data";

const task = (id: string, status: Task["status"]) => ({ id, status }) as Task;
const page = (tasks: Task[], nextCursor: string | null): TasksPage => ({ source: "test", tasks, nextCursor, error: null });
const failedOnly = (t: Task) => t.status === "failed";

describe("listMatchingTasks", () => {
  it("reads on past pages with no match until it finds one", async () => {
    const pages: Record<string, TasksPage> = {
      start: page([task("a", "succeeded")], "c1"),
      c1: page([task("b", "succeeded")], "c2"),
      c2: page([task("c", "failed"), task("d", "succeeded")], "c3"),
    };
    const list = vi.fn(async (c: string | null) => pages[c ?? "start"]);
    const got = await listMatchingTasks(list, failedOnly);
    expect(got.tasks.map((t) => t.id)).toEqual(["c"]);
    expect(got.nextCursor).toBe("c3");
    expect(list).toHaveBeenCalledTimes(3);
  });

  it("stops at the end, or after MAX_FILTER_PAGES pages", async () => {
    const end = vi.fn(async () => page([task("a", "succeeded")], null));
    expect((await listMatchingTasks(end, failedOnly)).tasks).toEqual([]);
    expect(end).toHaveBeenCalledTimes(1);

    let n = 0;
    const endless = vi.fn(async () => page([task(`t${n}`, "succeeded")], `c${++n}`));
    const got = await listMatchingTasks(endless, failedOnly, "c0");
    expect(endless).toHaveBeenCalledTimes(MAX_FILTER_PAGES);
    expect(endless).toHaveBeenNthCalledWith(1, "c0");
    expect(got.tasks).toEqual([]);
    expect(got.nextCursor).toBe(`c${MAX_FILTER_PAGES}`);
  });

  it("a page with a match is returned as is", async () => {
    const list = vi.fn(async () => page([task("a", "failed"), task("b", "succeeded")], "c1"));
    expect((await listMatchingTasks(list, failedOnly)).tasks.map((t) => t.id)).toEqual(["a"]);
    expect(list).toHaveBeenCalledTimes(1);
  });
});
