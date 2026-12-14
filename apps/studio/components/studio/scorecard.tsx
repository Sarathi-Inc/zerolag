import type { Measure, PoolScore, Scorecard as Card } from "@/lib/data";
import { formatUsd } from "@/lib/money";

/** The release gate's rules in plain words (the server's `improve.gate.RULE_TEXT`). */
const RULE_TEXT: Record<string, string> = {
  core: "a core test failed",
  core_live: "a core test fails on the live version too",
  gain: "it doesn't fix a failing test",
  regression: "it breaks tests that passed before",
  quality: "its replies score lower than the live version's",
  anchors: "the scorer disagrees with your own ratings",
  cost_time: "it costs or takes over 20% more than the live version on tests both pass, or over twice as much overall",
  reach: "it changes more than the learned rules",
  size: "it changes too many rules",
  clean: "a rule talks about tests or approvals",
};

/** Failed rules the owner can't waive (the server's `BLOCKING_FOR_OWNER`). */
const BLOCKING = new Set(["core", "regression", "reach", "clean"]);

export const ruleText = (rule: string) => RULE_TEXT[rule] ?? rule;

/** The failed rules the owner may accept, in plain words; none for a passed or missing scorecard. */
export function warningsOf(card: Card | null | undefined): string[] {
  return (card?.failed ?? []).filter((r) => r in RULE_TEXT && !BLOCKING.has(r)).map(ruleText);
}

function poolText(p: PoolScore | undefined): string {
  if (!p || p.total === 0) return "No tests yet";
  return `${p.passed}/${p.total} passed · ${p.fixed} fixed · ${p.broken} broken`;
}

/** The core row: also how many core tests fail on the live version as well. */
function coreText(card: Card): string {
  const text = poolText(card.pools?.core);
  const n = card.core?.failingLive ?? 0;
  return n > 0 ? `${text} · ${n} ${n === 1 ? "fails" : "fail"} on the live version too` : text;
}

function measureText(m: Measure | undefined, show: (n: number) => string): string {
  if (!m || m.live === null || m.candidate === null) return "Not measured";
  return `${show(m.live)} → ${show(m.candidate)}`;
}

/** How a proposal measured against the live version: per pool, quality, cost, time, and the
 *  scorer's agreement with the owner's ratings; the rule it failed, if any. */
export function Scorecard({ card }: { card: Card }) {
  const rows: [string, string][] = [
    ["Tests from feedback", poolText(card.pools?.learn)],
    ["Hidden tests", poolText(card.pools?.hidden)],
    ["Core tests", coreText(card)],
    ["Quality", measureText(card.score, (n) => n.toFixed(1))],
    ["Cost per test", measureText(card.cost, formatUsd)],
    ["Time per test", measureText(card.seconds, (n) => `${n.toFixed(1)} s`)],
    ["Agrees with your ratings", card.anchors?.ready ? `${card.anchors.agreed} of ${card.anchors.judged}` : "Not enough ratings yet"],
  ];
  return (
    <div className="flex flex-col gap-2">
      <div className="overflow-x-auto rounded-card border border-border">
        <table aria-label="Scorecard" className="w-full text-left text-[13px]">
          <thead className="bg-surface-muted text-muted">
            <tr>
              <th scope="col" className="px-3 py-2 font-medium">
                Measure
              </th>
              <th scope="col" className="px-3 py-2 font-medium">
                Result
              </th>
            </tr>
          </thead>
          <tbody className="divide-y divide-border text-text">
            {rows.map(([label, value]) => (
              <tr key={label}>
                <th scope="row" className="px-3 py-2 font-normal text-muted">
                  {label}
                </th>
                <td className="px-3 py-2">{value}</td>
              </tr>
            ))}
          </tbody>
        </table>
      </div>
      {card.failedRule ? <p className="text-[13px] text-danger">{`Didn't pass: ${ruleText(card.failedRule)}`}</p> : null}
    </div>
  );
}
