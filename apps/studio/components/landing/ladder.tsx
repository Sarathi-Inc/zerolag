import type { CSSProperties } from "react";
import { LadderRise } from "./ladder-rise";

const RUNGS = [
  {
    n: "01",
    title: "Ask",
    text: "Ask for anything in plain words. The Assistant uses your apps, the web and a browser.",
    style: { "--h": "64px", "--i": 0, "--c-soft": "var(--sun-soft)", "--c-ink": "var(--warn)" },
  },
  {
    n: "02",
    title: "Know",
    text: "It answers from your own documents and data, and shows where every answer came from.",
    style: { "--h": "112px", "--i": 1, "--c-soft": "var(--ok-soft)", "--c-ink": "var(--ok)" },
  },
  {
    n: "03",
    title: "Do",
    text: "Jobs that repeat become AI employees. They run on a schedule or when new mail arrives, and ask before risky actions.",
    style: { "--h": "160px", "--i": 2, "--c-soft": "var(--sky-soft)", "--c-ink": "var(--sky)" },
  },
];

export function Ladder() {
  return (
    <section className="section" id="ladder" aria-labelledby="ladder-title">
      <div className="wrap">
        <div className="head">
          <div>
            <span className="kicker">From asking to owning</span>
            <h2 id="ladder-title">
              Most teams are stuck at <em>asking.</em>
            </h2>
          </div>
          <p>
            Asking AI for help is the first step. Zerolag takes you the rest of the way: AI that knows your business,
            does the work, and stays yours.
          </p>
        </div>
        <LadderRise>
          {RUNGS.map((r) => (
            <li key={r.n} className="rung" style={r.style as CSSProperties}>
              <div className="step">
                <span className="n">{r.n}</span>
              </div>
              <h3>{r.title}</h3>
              <p>{r.text}</p>
            </li>
          ))}
          <li className="rung top" style={{ "--h": "208px", "--i": 3 } as CSSProperties}>
            <div className="step">
              <span className="n">04</span>
              <span className="here">Where Zerolag takes you</span>
            </div>
            <h3>Own</h3>
            <p>Each employee is tested and versioned, improves only with your approval, and can run on a system you own.</p>
          </li>
        </LadderRise>
      </div>
    </section>
  );
}
