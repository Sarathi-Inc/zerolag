import type { CSSProperties } from "react";
import { SendIcon } from "./icons";
import { TypedAsk } from "./typed-ask";

const tint = (soft: string, ink: string) => ({ "--tint": `var(${soft})`, "--tint-ink": `var(${ink})` }) as CSSProperties;

const TEAM = [
  {
    initials: "LF",
    name: "Lead follow-up",
    note: "Answered 42 new leads this week",
    meta: "v12 · 24/24 tests",
    chip: { kind: "ok", label: "All fine" },
    action: { kind: "btn-ghost", label: "Activity" },
    tint: tint("--ok-soft", "--ok"),
  },
  {
    initials: "IC",
    name: "Invoice chaser",
    note: "Stopped on Friday: the Gmail login expired",
    meta: "3 jobs waiting",
    chip: { kind: "warn", label: "Needs you" },
    action: { kind: "btn-primary", label: "Reconnect" },
    tint: tint("--warn-soft", "--warn"),
  },
  {
    initials: "SR",
    name: "Support replies",
    note: "Learned from 3 of your corrections",
    meta: "v8 · 18/18 tests",
    chip: { kind: "acc", label: "Improvement ready" },
    action: { kind: "btn-ghost", label: "Review" },
    tint: tint("--accent-soft", "--accent"),
  },
  {
    initials: "WR",
    name: "Weekly sales report",
    note: "You asked for this 3 times this month",
    meta: "from the Assistant",
    chip: { kind: "neu", label: "Suggested" },
    action: { kind: "btn-ghost", label: "Set it up" },
    tint: tint("--rose-soft", "--rose"),
  },
];

/** The example workspace under the hero: an ask box and a team of four AI employees. */
export function TeamPreview() {
  return (
    <div className="stage">
      <div
        className="window"
        role="img"
        aria-label="Example Zerolag workspace: an ask box, and a team of four AI employees with their status. Lead follow-up is fine, Invoice chaser needs you, Support replies has an improvement ready, and a weekly sales report is suggested."
      >
        <div className="win-top">
          <span className="title">
            <svg viewBox="0 0 26 26" aria-hidden="true" className="brand-mini">
              <rect width="26" height="26" rx="8" fill="currentColor" />
            </svg>
            Your team
          </span>
          <span className="tag">Example workspace</span>
        </div>
        <div className="ask">
          <span className="q">
            <TypedAsk />
            <span className="caret" />
          </span>
          <span className="send">
            <SendIcon />
          </span>
        </div>
        <div className="team-head">
          <strong>4 AI employees · 1 needs you</strong>
          <span>Monday, 9:02</span>
        </div>
        <ul className="team">
          {TEAM.map((m) => (
            <li key={m.initials} className="row" style={m.tint}>
              <span className="av-sm">{m.initials}</span>
              <span className="who">
                <strong>{m.name}</strong>
                <span>{m.note}</span>
              </span>
              <span className="meta">{m.meta}</span>
              <span className={`chip ${m.chip.kind}`}>{m.chip.label}</span>
              <span className={`btn ${m.action.kind} btn-sm`}>{m.action.label}</span>
            </li>
          ))}
        </ul>
      </div>
    </div>
  );
}
