import type { TestReply } from "../data/types";

export const RETURN_POLICY_REPLY: TestReply = {
  text: "Our return policy allows returns within 30 days of delivery for a full refund. The item should be in its original condition and packaging.",
  tool: { name: "Search knowledge base", input: "return policy", output: "Returns & Refund Policy.pdf, page 2: Returns within 30 days of delivery." },
  citations: ["Returns & Refund Policy.pdf"],
  latencyMs: 1200,
};

export const FALLBACK_REPLY: TestReply = {
  text: "I couldn't find that in the knowledge base. I can pass this to the support team if you'd like.",
  tool: { name: "Search knowledge base", input: "(your question)", output: "No matching passages." },
  citations: [],
  latencyMs: 900,
};
