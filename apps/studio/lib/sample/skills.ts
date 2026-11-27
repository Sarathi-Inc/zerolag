import type { Skill } from "../data/types";

const s = (id: string, name: string, description: string, version = "1.0"): Skill => ({
  id, name, description, version, status: "enabled", enabled: true,
});

export const SAMPLE_SKILLS: Record<string, Skill[]> = {
  "customer-support-agent": [
    s("skill-1", "Order status lookup", "Finds an order and explains where it is.", "1.2"),
    s("skill-2", "Refund policy answer", "Answers refund questions with the policy cited."),
    s("skill-3", "Escalate to a human", "Hands over with a short summary of the issue."),
    s("skill-4", "Tone check", "Keeps replies polite and short."),
  ],
  "lead-qualifier": [s("skill-5", "Lead scoring", "Scores a lead from 0 to 100 against your ideal customer.")],
  "daily-report-bot": [s("skill-6", "Summarize metrics", "Turns query results into a short summary.")],
};
