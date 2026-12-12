"use client";

import { notFound } from "next/navigation";

// Old tab URLs (Test, Activity, Versions, Changes, Feedback, Knowledge, Tools, Memory, Browser,
// Skills, Schedule, an employee's Permissions and Settings) have no page of their own: the agent
// layout sends each to its new home before this renders. Anything else here doesn't exist.
export default function Page() {
  notFound();
}
