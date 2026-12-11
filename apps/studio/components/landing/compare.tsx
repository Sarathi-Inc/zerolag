const ROWS = [
  { label: "Runs on", personal: "The maker's cloud", open: "Your computer or server", zerolag: "Your server, always on" },
  { label: "AI model", personal: "The maker's", open: "Your choice, or local", zerolag: "Your choice: Claude or GPT today" },
  { label: "Open source", personal: "No", open: "Yes", zerolag: "Yes" },
  { label: "Built for", personal: "One person", open: "One person or a small business", zerolag: "Businesses that need proof" },
  {
    label: "How it improves",
    personal: "When the maker ships an update",
    open: "Edits its own instructions or skills",
    zerolag: "Proposes a change to the rules it learned",
  },
  {
    label: "Proof before a change goes live",
    personal: "Up to the maker",
    open: "Usually applied directly",
    zerolag: "Passes your saved tests, then waits for your OK",
    key: true,
  },
];

export function Compare() {
  return (
    <section className="section" id="compare" aria-labelledby="compare-title">
      <div className="wrap">
        <div className="head">
          <div>
            <span className="kicker">How Zerolag compares</span>
            <h2 id="compare-title">
              Others improve. <em>Zerolag proves it.</em>
            </h2>
          </div>
          <p>Many AI agents now learn as they go. Few show you that a change made the work better before it goes live.</p>
        </div>
        {/* Focusable so keyboard users can scroll the table sideways on small screens. */}
        <div className="compare-wrap" role="region" aria-label="Comparison table" tabIndex={0}>
          <table className="compare">
            <thead>
              <tr>
                <th scope="col">
                  <span className="sr-only">What matters</span>
                </th>
                <th scope="col">
                  Personal AI agents<span className="ex">Meta Muse, Gemini Spark</span>
                </th>
                <th scope="col">
                  Open-source agents<span className="ex">OpenClaw, Hermes Agent, OpenCompany</span>
                </th>
                <th scope="col" className="zl">
                  Zerolag<span className="ex">Self-evolving AI employees</span>
                </th>
              </tr>
            </thead>
            <tbody>
              {ROWS.map((r) => (
                <tr key={r.label} className={r.key ? "key" : undefined}>
                  <th scope="row">{r.label}</th>
                  <td>{r.personal}</td>
                  <td>{r.open}</td>
                  <td className="zl">{r.zerolag}</td>
                </tr>
              ))}
            </tbody>
          </table>
        </div>
        <p className="compare-note">Based on each product&apos;s public pages, December 2026.</p>
      </div>
    </section>
  );
}
