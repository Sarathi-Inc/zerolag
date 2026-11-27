const W = 560;
const H = 220;
const PAD = { top: 12, right: 8, bottom: 28, left: 44 };

function money(n: number) {
  return `$${n.toFixed(2)}`;
}
function day(date: string) {
  return new Date(`${date}T00:00:00Z`).toLocaleDateString("en-US", { weekday: "short", timeZone: "UTC" });
}

/** 7-day spend bars. Colours come from tokens via currentColor and fill utilities. */
export function UsageChart({ daily }: { daily: { date: string; spent_usd: number }[] }) {
  const max = Math.max(0.01, ...daily.map((d) => d.spent_usd));
  const top = Math.ceil(max * 10) / 10;
  const plotW = W - PAD.left - PAD.right;
  const plotH = H - PAD.top - PAD.bottom;
  const slot = plotW / daily.length;
  const barW = Math.min(36, slot * 0.6);
  const ticks = [0, top / 2, top];
  const y = (v: number) => PAD.top + plotH - (v / top) * plotH;
  const total = daily.reduce((a, d) => a + d.spent_usd, 0);
  const label = `Daily spend over the last 7 days, in US dollars. Total ${money(total)}.`;

  return (
    <figure className="m-0">
      <svg viewBox={`0 0 ${W} ${H}`} role="img" aria-label={label} className="h-auto w-full text-primary">
        {ticks.map((t) => (
          <g key={t}>
            <line x1={PAD.left} x2={W - PAD.right} y1={y(t)} y2={y(t)} stroke="currentColor" className="text-border" strokeWidth="1" />
            <text x={PAD.left - 8} y={y(t) + 4} textAnchor="end" fontSize="11" fill="currentColor" className="text-muted">
              {money(t)}
            </text>
          </g>
        ))}
        {daily.map((d, n) => {
          const h = (d.spent_usd / top) * plotH;
          const x = PAD.left + n * slot + (slot - barW) / 2;
          return (
            <g key={d.date}>
              <rect data-bar={d.date} x={x} y={y(d.spent_usd)} width={barW} height={Math.max(h, 1)} rx="4" fill="currentColor" />
              <text x={x + barW / 2} y={H - 8} textAnchor="middle" fontSize="11" fill="currentColor" className="text-muted">
                {day(d.date)}
              </text>
            </g>
          );
        })}
      </svg>
      <table className="sr-only">
        <caption>Daily spend, last 7 days</caption>
        <thead>
          <tr>
            <th scope="col">Day</th>
            <th scope="col">Spend</th>
          </tr>
        </thead>
        <tbody>
          {daily.map((d) => (
            <tr key={d.date}>
              <th scope="row">{d.date}</th>
              <td>{money(d.spent_usd)}</td>
            </tr>
          ))}
        </tbody>
      </table>
    </figure>
  );
}
