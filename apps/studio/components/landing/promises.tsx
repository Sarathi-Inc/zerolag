import type { ReactNode } from "react";
import { ClockIcon, CycleIcon, KeyIcon, ShieldIcon } from "./icons";

const PROMISES: { title: string; text: string; icon: ReactNode; mark: string; receipt: string }[] = [
  {
    title: "Tested",
    text: "Built agents pass their test cases before they go live. Every correction you make becomes a saved test that each later change must pass.",
    icon: <ShieldIcon />,
    mark: "✓",
    receipt: "24 of 24 saved tests passed · v12",
  },
  {
    title: "Improving",
    text: "It learns from your feedback and proposes tested improvements. You approve each one, and you can undo any of them.",
    icon: <CycleIcon />,
    mark: "v8",
    receipt: "approved by you · Dec 10 · revert any time",
  },
  {
    title: "Always on",
    text: "Employees run on a server, day and night. Routines keep going when your laptop is closed.",
    icon: <ClockIcon />,
    mark: "06:00",
    receipt: "every weekday · last run 2 h ago",
  },
  {
    title: "Yours",
    text: "Zerolag is open source, so you can run it on your own servers. The agents you build run on hosted Zerolag or on your own copy of it.",
    icon: <KeyIcon />,
    mark: "↗",
    receipt: "API · MCP · A2A · your own copy",
  },
];

export function Promises() {
  return (
    <section className="section" id="promises" aria-labelledby="promises-title">
      <div className="wrap">
        <div className="head">
          <div>
            <span className="kicker">Tested · Improving · Always on · Yours</span>
            <h2 id="promises-title">
              Why you can <em>stop checking.</em>
            </h2>
          </div>
          <p>
            Four promises sit under every AI employee. They hold on day one, and they hold when the model underneath
            changes.
          </p>
        </div>
        <div className="promises">
          {PROMISES.map((p) => (
            <div key={p.title} className="promise">
              <span className="ic">{p.icon}</span>
              <h3>{p.title}</h3>
              <p>{p.text}</p>
              <div className="receipt">
                <b>{p.mark}</b>
                {p.receipt}
              </div>
            </div>
          ))}
        </div>
      </div>
    </section>
  );
}
