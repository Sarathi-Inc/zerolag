// A run's trace (technical guide §17, #169): Jaeger, searched by the run's ID. Every span
// of a run carries `execution.id` (agent_telemetry), across the gateway, the worker and
// the model proxy, so one search finds them all.

export function traceUrl(runId: string, base?: string): string {
  const root = (base ?? process.env.NEXT_PUBLIC_TRACES_URL ?? "http://127.0.0.1:16686").replace(/\/$/, "");
  const tags = encodeURIComponent(JSON.stringify({ "execution.id": runId }));
  // Jaeger 2's search needs a time window and a limit, or it answers 400. A run can
  // wait days for an approval, so look back a week.
  return `${root}/search?service=agent-worker&lookback=7d&limit=20&tags=${tags}`;
}
