import type { Template } from "../data/types";

/** The Level 1 starter prompts: each is a chat or a one-shot input → output agent. */
export const LEVEL1_TEMPLATES: Template[] = [
  {
    id: "tpl-faq",
    name: "Customer FAQ assistant",
    description: "Answers common customer questions",
    icon: "headset",
    group: "Chat agents",
    prompt:
      "Build a customer FAQ assistant that answers common questions about our product, shipping and returns, and points people to our support email when it doesn't know.",
  },
  {
    id: "tpl-writing",
    name: "Writing assistant",
    description: "Drafts and polishes emails and short docs",
    icon: "pen",
    group: "Chat agents",
    prompt: "Build a writing assistant that helps me draft, rewrite and polish emails and short documents in a clear, professional voice.",
  },
  {
    id: "tpl-tickets",
    name: "Ticket classifier",
    description: "Sorts a ticket by category and urgency",
    icon: "tag",
    group: "Input → output",
    prompt:
      "Build a ticket classifier: I paste a customer ticket and it returns the category, the urgency (low, medium or high) and a one-line summary as JSON.",
  },
  {
    id: "tpl-meetings",
    name: "Meeting-notes summarizer",
    description: "Turns raw notes into decisions and actions",
    icon: "notes",
    group: "Input → output",
    prompt:
      "Build a meeting-notes summarizer: I paste raw meeting notes and it returns a short summary, the key decisions and the action items with owners.",
  },
];
