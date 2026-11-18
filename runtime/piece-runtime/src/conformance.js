// Conformance runner (ADR 0009 §2): runs scripted cases against vetted bundles, with
// the network replaced by each case's scripted responses. Reads JSON from stdin:
//   { lock, dir, jobs: [{ piece, action, credential, props, writes, network: [...] }] }
// and prints one result per job: the action's result plus the requests it sent.
// A job with `live: true` and `egress: [hosts]` reaches the real provider instead
// (scripts/test_canary.py, opt-in).
// The Python conformance test checks those against the catalog.

import { loadBundles } from './bundles.js';
import { runInWorker } from './host.js';

const chunks = [];
for await (const chunk of process.stdin) chunks.push(chunk);
const { lock, dir, jobs } = JSON.parse(Buffer.concat(chunks).toString('utf8'));
const { bundles, refused } = loadBundles({ lockPath: lock, dir });
const results = [];
for (const job of jobs) {
  const bundle = bundles.get(job.piece);
  if (!bundle) {
    const why = refused.find((r) => r.name === job.piece)?.reason ?? 'not in the lock';
    results.push({ ok: false, error: { code: 'bundle_refused', message: why } });
    continue;
  }
  if (job.mode === 'describe') {
    results.push(await runInWorker(bundle, { mode: 'describe' }));
    continue;
  }
  results.push(
    await runInWorker(bundle, {
      mode: 'run',
      action: job.action,
      credential: job.credential,
      props: job.props ?? {},
      writes: job.writes === true,
      // Live (the opt-in canaries): the real provider, limited to the catalog's hosts.
      egress: job.live ? job.egress : [],
      network: job.live ? undefined : job.network ?? [],
      call: { tenant_id: 'conformance', execution_id: 'conformance' },
    }),
  );
}
process.stdout.write(JSON.stringify(results));
