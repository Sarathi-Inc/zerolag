// The piece runtime's HTTP API (ADR 0009 §2). Only the worker's connector activity
// calls it, over a local channel, with a shared bearer token.
//
//   GET  /healthz        loaded pieces, and any bundle refused at start
//   GET  /v1/pieces      each piece's version, SHA-256 and actions
//   POST /v1/run         run one action:
//        { piece, action, credential, props, egress: [hosts], writes, call: { tenant_id, execution_id, ... } }
//     `writes`: the catalog says the action changes something (a 5xx then ends it, unretried).
//     `credential` is the connection's: { type: api_key | oauth2 | basic | custom, ... }.
//     -> { ok: true, output, files } | { ok: false, error: { code, message, retryable } }
//
// Settings (environment):
//   PIECE_RUNTIME_TOKEN        required; the bearer token callers present
//   PIECE_RUNTIME_HOST/PORT    default 127.0.0.1:8484
//   PIECES_LOCK, PIECES_DIR    default ../../connectors/pieces.lock and ../pieces
//   PIECE_RUNTIME_TIMEOUT_MS   per action, default 60000
//   PIECE_RUNTIME_CONCURRENCY  actions at once, default 8; more get 503 (retryable)

import { createServer } from 'node:http';
import { timingSafeEqual, createHash } from 'node:crypto';
import { fileURLToPath } from 'node:url';
import { loadBundles } from './bundles.js';
import { runInWorker } from './host.js';

const MAX_BODY = 5 * 1024 * 1024;
// W3C trace context (#38): the caller's trace, so the runtime's log lines correlate with
// the run's spans. The runtime exports no spans itself: in a sandbox it may reach only
// the run's allowed hosts, never a collector. A malformed header is ignored.
const TRACEPARENT = /^00-([0-9a-f]{32})-([0-9a-f]{16})-[0-9a-f]{2}$/;

export function traceOf(headers) {
  const match = TRACEPARENT.exec(String(headers?.traceparent ?? '').trim());
  if (!match || /^0+$/.test(match[1]) || /^0+$/.test(match[2])) return {};
  return { trace_id: match[1], parent_span_id: match[2] };
}

export async function createRuntime({
  token,
  lockPath,
  dir,
  timeoutMs = 60_000,
  concurrency = 8,
  log = (event) => console.log(JSON.stringify(event)),
}) {
  if (!token || token.length < 16) throw new Error('PIECE_RUNTIME_TOKEN must be at least 16 characters');
  const { bundles, refused } = loadBundles({ lockPath, dir });
  for (const r of refused) log({ event: 'bundle_refused', piece: r.name, reason: r.reason });
  const descriptions = new Map();
  for (const bundle of bundles.values()) {
    const result = await runInWorker(bundle, { mode: 'describe' }, { timeoutMs });
    if (result.ok) descriptions.set(bundle.name, result.description);
    else log({ event: 'bundle_unloadable', piece: bundle.name, reason: result.error.message });
  }
  const expected = createHash('sha256').update(token).digest();
  let running = 0;

  const authorized = (req) => {
    const header = req.headers.authorization ?? '';
    const presented = createHash('sha256').update(header.replace(/^Bearer /, '')).digest();
    return header.startsWith('Bearer ') && timingSafeEqual(presented, expected);
  };

  const server = createServer(async (req, res) => {
    const reply = (status, body) => {
      const data = JSON.stringify(body);
      res.writeHead(status, { 'content-type': 'application/json', 'content-length': Buffer.byteLength(data) });
      res.end(data);
    };
    try {
      if (req.method === 'GET' && req.url === '/healthz') {
        return reply(200, { ok: true, pieces: [...descriptions.keys()], refused });
      }
      if (!authorized(req)) return reply(401, { error: 'unauthorized' });
      if (req.method === 'GET' && req.url === '/v1/pieces') {
        return reply(200, {
          pieces: Object.fromEntries(
            [...descriptions].map(([name, d]) => {
              const { entry } = bundles.get(name);
              return [name, { version: entry.version, sha256: entry.sha256, ...d }];
            }),
          ),
        });
      }
      if (req.method !== 'POST' || req.url !== '/v1/run') return reply(404, { error: 'not found' });
      const body = await readJson(req);
      const problem = invalid(body, descriptions);
      if (problem) return reply(problem.status, { error: problem.message });
      if (running >= concurrency) {
        return reply(503, { error: 'busy', retryable: true });
      }
      running += 1;
      const started = Date.now();
      try {
        const result = await runInWorker(
          bundles.get(body.piece),
          {
            mode: 'run',
            action: body.action,
            credential: body.credential,
            props: body.props ?? {},
            egress: body.egress,
            writes: body.writes === true,
            call: body.call ?? {},
          },
          { timeoutMs },
        );
        // IDs and outcome only: never the credential, props or output.
        log({
          event: 'action',
          ...traceOf(req.headers),
          piece: body.piece,
          action: body.action,
          tenant_id: body.call?.tenant_id,
          execution_id: body.call?.execution_id,
          ok: result.ok,
          code: result.error?.code,
          ms: Date.now() - started,
        });
        return reply(200, result);
      } finally {
        running -= 1;
      }
    } catch (error) {
      if (error.status) return reply(error.status, { error: error.message });
      log({ event: 'error', ...traceOf(req.headers), message: String(error?.message ?? error).slice(0, 200) });
      return reply(500, { error: 'internal error' });
    }
  });
  return { server, bundles, refused, descriptions };
}

function invalid(body, descriptions) {
  if (!body || typeof body !== 'object') return { status: 400, message: 'a JSON object is required' };
  const description = descriptions.get(body.piece);
  if (!description) return { status: 404, message: `no piece '${body.piece}'` };
  if (!description.actions.some((a) => a.name === body.action)) {
    return { status: 404, message: `no action '${body.action}' in '${body.piece}'` };
  }
  if (!Array.isArray(body.egress) || !body.egress.every((h) => typeof h === 'string' && h)) {
    return { status: 400, message: 'egress must list the hosts the connector may reach' };
  }
  if (body.props !== undefined && (typeof body.props !== 'object' || Array.isArray(body.props))) {
    return { status: 400, message: 'props must be an object' };
  }
  return null;
}

async function readJson(req) {
  let size = 0;
  const chunks = [];
  for await (const chunk of req) {
    size += chunk.length;
    if (size > MAX_BODY) throw Object.assign(new Error('request too large'), { status: 413 });
    chunks.push(chunk);
  }
  try {
    return JSON.parse(Buffer.concat(chunks).toString('utf8'));
  } catch {
    throw Object.assign(new Error('invalid JSON'), { status: 400 });
  }
}

if (process.argv[1] === fileURLToPath(import.meta.url)) {
  const here = new URL('.', import.meta.url);
  const { server } = await createRuntime({
    token: process.env.PIECE_RUNTIME_TOKEN,
    lockPath: process.env.PIECES_LOCK ?? fileURLToPath(new URL('../../../connectors/pieces.lock', here)),
    dir: process.env.PIECES_DIR ?? fileURLToPath(new URL('../pieces', here)),
    timeoutMs: Number(process.env.PIECE_RUNTIME_TIMEOUT_MS ?? 60_000),
    concurrency: Number(process.env.PIECE_RUNTIME_CONCURRENCY ?? 8),
  });
  const port = Number(process.env.PIECE_RUNTIME_PORT ?? 8484);
  const host = process.env.PIECE_RUNTIME_HOST ?? '127.0.0.1';
  server.listen(port, host, () => console.log(JSON.stringify({ event: 'listening', host, port })));
}
