import { Fragment } from "react";
import { LoopStepper } from "./loop-stepper";

const FEEDBACK = [
  { text: "“Always put the order number first.”", date: "2026-12-08", label: "Dec 8" },
  { text: "“Refunds only within 30 days of delivery.”", date: "2026-12-09", label: "Dec 9" },
  { text: "“Too formal. Write the way we do.”", date: "2026-12-10", label: "Dec 10" },
];

const RULES = [
  { kind: "add", text: "+ Put the order number in the first line." },
  { kind: "add", text: "+ Offer a refund only within 30 days of delivery." },
  { kind: "del", text: "− Open with a formal greeting." },
  { kind: "add", text: "+ Write plainly and warmly, like the owner's edits." },
];

const TESTS = [
  { name: "Order number in the first line", v7: false, v8: true },
  { name: "Refund window respected", v7: false, v8: true },
  { name: "Tone matches your edits", v7: false, v8: true },
  { name: "15 earlier tests", v7: true, v8: true },
];

const mark = (ok: boolean) => <td className={ok ? "y" : "n"}>{ok ? "✓" : "✕"}</td>;

export function LearningLoop() {
  return (
    <section className="section band" id="proof" aria-labelledby="proof-title">
      <div className="wrap">
        <LoopStepper
          intro={
            <>
              <span className="kicker">The learning loop</span>
              <h2 id="proof-title">
                It gets better. <em>You stay in charge.</em>
              </h2>
              <p className="lede">
                Every correction you make becomes a saved test. Zerolag proposes a fix, proves it on all of your tests,
                and waits for your OK. Nothing changes without you, and any change can be undone in one click.
              </p>
            </>
          }
          head={
            <div className="p-head">
              <span className="av-sm">SR</span>
              <div>
                <strong>Support replies</strong>
                <span>Version 8 is ready for you</span>
              </div>
              <time dateTime="2026-12-10T14:20">Dec 10 · 14:20</time>
            </div>
          }
          parts={{
            fb: (
              <>
                <h3>From your feedback</h3>
                <ul className="fb">
                  {FEEDBACK.map((f) => (
                    <li key={f.date}>
                      <span>{f.text}</span>
                      <time dateTime={f.date}>{f.label}</time>
                    </li>
                  ))}
                </ul>
              </>
            ),
            rules: (
              <>
                <h3>Learned rules</h3>
                <pre className="diff">
                  {RULES.map((r, j) => (
                    <Fragment key={r.text}>
                      {j > 0 && "\n"}
                      <span className={r.kind}>{r.text}</span>
                    </Fragment>
                  ))}
                </pre>
              </>
            ),
            tests: (
              <>
                <h3>Saved tests</h3>
                <table className="tests">
                  <thead>
                    <tr>
                      <th scope="col">Test</th>
                      <th scope="col">v7</th>
                      <th scope="col">v8</th>
                    </tr>
                  </thead>
                  <tbody>
                    {TESTS.map((t) => (
                      <tr key={t.name}>
                        <td>{t.name}</td>
                        {mark(t.v7)}
                        {mark(t.v8)}
                      </tr>
                    ))}
                  </tbody>
                  <tfoot>
                    <tr>
                      <td>Passed</td>
                      <td>15/18</td>
                      <td className="y">18/18</td>
                    </tr>
                  </tfoot>
                </table>
              </>
            ),
            decide: (
              <div className="decide">
                <span className="btn btn-primary btn-sm">Approve</span>
                <span className="btn btn-ghost btn-sm">Discard</span>
                <small>Version 7 stays one click away.</small>
              </div>
            ),
          }}
        />
      </div>
    </section>
  );
}
