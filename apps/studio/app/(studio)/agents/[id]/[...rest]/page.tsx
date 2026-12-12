"use client";

import { notFound } from "next/navigation";

// Old tab URLs (Test, Activity, Versions, Changes, Feedback, Knowledge, Tools, Memory, Browser,
// Skills, Schedule, an employee's Permissions and Settings) have no page of their own. The agent
// layout checks `redirectFor` on every path change, both when it loads (a bookmark) and while it
// stays mounted (an in-app link), and renders nothing under it until the redirect lands, so this
// never renders for them. Anything else here doesn't exist.
export default function Page() {
  notFound();
}
