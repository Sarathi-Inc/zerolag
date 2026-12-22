import { CodeTabs } from "./code-tabs";

const KEEPS = ["Memory", "Rules they learned", "Approvals", "App connections", "Saved tests", "Versions", "Activity log"];

// Each panel is the draft's preformatted text: one line per entry, spans for the colours.
const API = (
  <>
    <span className="c"># Call a built agent as an API</span>
    {"\ncurl $ZEROLAG/agents/support-replies/v1/runs \\\n  -H "}
    <span className="s">&quot;Authorization: Bearer $KEY&quot;</span>
    {" \\\n  -d "}
    <span className="s">{`'{"input": "Where is order 4417?"}'`}</span>
    {"\n\n"}
    <span className="c">{`# → {"output": "Order 4417 left our warehouse on Dec 9…"}`}</span>
  </>
);

const MCP = (
  <>
    <span className="c">{"// Add it to any MCP client"}</span>
    {"\n{\n  "}
    <span className="k">&quot;mcpServers&quot;</span>
    {": {\n    "}
    <span className="k">&quot;support-replies&quot;</span>
    {": {\n      "}
    <span className="k">&quot;url&quot;</span>
    {": "}
    <span className="s">&quot;https://your-host/agents/support-replies/mcp&quot;</span>
    {"\n    }\n  }\n}"}
  </>
);

const A2A = (
  <>
    <span className="c"># Other agents find it by its card</span>
    {"\ncurl $ZEROLAG/agents/support-replies/.well-known/agent-card.json\n\n"}
    <span className="c"># …and send it work over A2A</span>
    {"\ncurl $ZEROLAG/agents/support-replies/a2a \\\n  -d "}
    <span className="s">{`'{"method": "message/send", …}'`}</span>
  </>
);

export function Ownership() {
  return (
    <section className="section" id="own" aria-labelledby="own-title" style={{ background: "var(--bg-alt)" }}>
      <div className="wrap">
        <div className="head">
          <div>
            <span className="kicker">Own your intelligence</span>
            <h2 id="own-title">
              Anyone can rent the model. <em>Only you own the work.</em>
            </h2>
          </div>
          <p>
            The model underneath is rented, and better ones arrive every few months. Your employees, the rules they
            learned, their tests and memory are yours, and they stay when the model changes.
          </p>
        </div>
        <div className="stack">
          <div className="layer biz">
            <span className="lbl">On top</span>
            <div>
              <h3>Your business</h3>
              <p>Customers, deals, invoices, the inbox.</p>
            </div>
          </div>
          <div className="layer yours">
            <span className="lbl">Yours</span>
            <div>
              <h3>Your AI employees</h3>
              <div className="chips">
                {KEEPS.map((k) => (
                  <span key={k}>{k}</span>
                ))}
              </div>
            </div>
          </div>
          <div className="layer model">
            <span className="lbl">Rented</span>
            <div>
              <h3>
                The model: <span className="model-name">Claude</span>
              </h3>
              <p>Rented through Zerolag&apos;s gateway, with a daily spending cap. Your employees&apos; rules, tests and memory live in Zerolag, not in the model.</p>
            </div>
          </div>
        </div>

        <div className="calls">
          <div>
            <h3>Agents you build run inside Zerolag.</h3>
            <p>
              Call one as an API, plug it into your AI tools as an MCP server, or let other agents work with it over
              A2A. They run on hosted Zerolag or on your own copy of Zerolag.
            </p>
          </div>
          <CodeTabs panels={{ api: API, mcp: MCP, a2a: A2A }} />
        </div>
      </div>
    </section>
  );
}
