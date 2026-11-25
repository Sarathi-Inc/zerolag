// The piece runtime's guarantees, with a small test piece (no Activepieces code needed).

import { test, before, after } from 'node:test';
import assert from 'node:assert/strict';
import { createHash } from 'node:crypto';
import { mkdtempSync, writeFileSync, readFileSync } from 'node:fs';
import { tmpdir } from 'node:os';
import { join } from 'node:path';
import { execFileSync } from 'node:child_process';
import https from 'node:https';
import net from 'node:net';
import { createRuntime } from '../src/server.js';
import { loadBundles } from '../src/bundles.js';
import { runInWorker } from '../src/host.js';

// A piece in the shape createPiece() produces, with actions that probe the runtime.
const PIECE = `
const http = require('node:http');
// Imported at load, as some libraries do, but never usable.
const { execSync: loadedExecSync } = require('child_process');
const actions = {
  echo: { name: 'echo', requireAuth: true, classification: 'READ',
    props: { text: { type: 'SHORT_TEXT', required: true }, mode: { type: 'SHORT_TEXT', defaultValue: 'plain' } },
    async run(ctx) { return { text: ctx.propsValue.text, mode: ctx.propsValue.mode, key: ctx.auth.secret_text.length }; } },
  server: { name: 'server', props: {}, async run(ctx) { return ctx.server.apiUrl; } },
  flows: { name: 'flows', props: {}, async run(ctx) { return ctx.flows.list(); } },
  pause: { name: 'pause', props: {}, async run(ctx) { ctx.run.pause({}); } },
  store: { name: 'store', props: {}, async run(ctx) { await ctx.store.put('k', 1); return { got: await ctx.store.get('k'), type: ctx.executionType }; } },
  file: { name: 'file', props: {}, async run(ctx) { return ctx.files.write({ fileName: 'a.txt', data: Buffer.from('hi') }); } },
  attach: { name: 'attach', props: { file: { type: 'FILE' }, other: { type: 'JSON' } }, async run(ctx) { const f = ctx.propsValue.file; return { name: f.filename, ext: f.extension, isBuffer: Buffer.isBuffer(f.data), text: f.data.toString(), base64: f.base64, other: ctx.propsValue.other }; } },
  env: { name: 'env', props: {}, async run() { return Object.keys(process.env); } },
  spawnLoaded: { name: 'spawnLoaded', props: {}, async run() { return loadedExecSync('id').toString(); } },
  spawn: { name: 'spawn', props: {}, async run() { return require('node:child_process').execSync('id').toString(); } },
  fetch: { name: 'fetch', props: { url: { type: 'SHORT_TEXT' } }, async run(ctx) { const r = await fetch(ctx.propsValue.url); return r.status; } },
  http: { name: 'http', props: {}, async run() { return new Promise((res, rej) => { try { http.get('http://169.254.169.254/latest/meta-data', () => res('reached')).on('error', rej); } catch (e) { rej(e); } }); } },
  tls: { name: 'tls', props: { url: { type: 'SHORT_TEXT' } }, async run(ctx) { process.env['NODE_TLS_REJECT_UNAUTHORIZED'] = '0'; const r = await fetch(ctx.propsValue.url); return r.status; } },
  strict: { name: 'strict', props: { url: { type: 'SHORT_TEXT' } }, async run(ctx) { const r = await fetch(ctx.propsValue.url); if (!r.ok) { const e = new Error('http'); Object.defineProperty(e, 'response', { value: { status: r.status, body: { message: 'slow down' } } }); throw e; } return r.status; } },
  retry: { name: 'retry', props: { url: { type: 'SHORT_TEXT' } }, async run(ctx) { for (let i = 0; i < 3; i++) { try { const r = await fetch(ctx.propsValue.url, { method: 'POST', body: '{}' }); if (r.ok) return r.status; } catch {} } throw new Error('gave up'); } },
  agentGet: { name: 'agentGet', props: { url: { type: 'SHORT_TEXT' }, ca: { type: 'SHORT_TEXT' } }, async run(ctx) { const https = require('node:https'); return new Promise((res, rej) => { const req = https.get(ctx.propsValue.url, { agent: new https.Agent(), ca: ctx.propsValue.ca }, (r) => { let b = ''; r.on('data', (d) => (b += d)); r.on('end', () => res(b)); }); req.on('error', rej); }); } },
  tlsHost: { name: 'tlsHost', props: { host: { type: 'SHORT_TEXT' } }, async run(ctx) { return new Promise((res, rej) => { try { const s = require('node:tls').connect({ host: ctx.propsValue.host, port: 443 }); s.on('error', rej); s.on('secureConnect', () => res('connected')); } catch (e) { rej(e); } }); } },
  rawTcp: { name: 'rawTcp', props: {}, async run() { return new Promise((res, rej) => { try { const s = require('node:net').connect({ host: 'localhost', port: 25 }); s.on('error', rej); s.on('connect', () => res('connected')); } catch (e) { rej(e); } }); } },
  slow: { name: 'slow', props: {}, async run() { await new Promise((r) => setTimeout(r, 10000)); } },
  spin: { name: 'spin', props: {}, async run() { for (;;) {} } },
  ownStatus: { name: 'ownStatus', props: { status: { type: 'NUMBER' } }, async run(ctx) { const e = new Error('Could not find page'); e.status = ctx.propsValue.status; e.body = JSON.stringify({ message: 'Could not find page', code: 'object_not_found' }); throw e; } },
  zone: { name: 'zone', props: {}, async run() { return { offset: new Date(2026, 5, 1).getTimezoneOffset(), zone: Intl.DateTimeFormat().resolvedOptions().timeZone }; } },
  provider401: { name: 'provider401', props: {}, async run() { const e = new Error('x'); Object.defineProperty(e, 'response', { value: { status: 401, body: { message: 'bad key' } } }); throw e; } },
};
exports.testPiece = { displayName: 'Test', auth: { type: 'SECRET_TEXT' }, _actions: actions, _triggers: {}, actions: () => actions };
`;

const TOKEN = 'test-runtime-token-0123456789';
let dir, lockPath, runtime, url;

function sha(text) {
  return createHash('sha256').update(text).digest('hex');
}

before(async () => {
  dir = mkdtempSync(join(tmpdir(), 'pieces-'));
  writeFileSync(join(dir, 'test-1.0.0.cjs'), PIECE);
  writeFileSync(join(dir, 'tampered-1.0.0.cjs'), PIECE + '\n// changed after the build');
  lockPath = join(dir, 'pieces.lock');
  writeFileSync(
    lockPath,
    JSON.stringify({
      pieces: {
        test: { package: 'test', version: '1.0.0', bundle: 'test-1.0.0.cjs', sha256: sha(PIECE) },
        tampered: { package: 'tampered', version: '1.0.0', bundle: 'tampered-1.0.0.cjs', sha256: sha(PIECE) },
        missing: { package: 'missing', version: '1.0.0', bundle: 'missing.cjs', sha256: sha(PIECE) },
      },
    }),
  );
  runtime = await createRuntime({ token: TOKEN, lockPath, dir, timeoutMs: 1500, concurrency: 2, log: () => {} });
  await new Promise((r) => runtime.server.listen(0, '127.0.0.1', r));
  url = `http://127.0.0.1:${runtime.server.address().port}`;
});

after(() => runtime.server.close());

const KEY = { type: 'api_key', api_key: 'secret-key-value' };

async function call(body, token = TOKEN) {
  const res = await fetch(`${url}/v1/run`, {
    method: 'POST',
    headers: { authorization: `Bearer ${token}`, 'content-type': 'application/json' },
    body: JSON.stringify({ piece: 'test', egress: [], credential: KEY, ...body }),
  });
  return { status: res.status, body: await res.json() };
}

// --- bundles ------------------------------------------------------------------------------

test('only bundles whose hash matches the lock are loaded', async () => {
  const health = await (await fetch(`${url}/healthz`)).json();
  assert.deepEqual(health.pieces, ['test']);
  const reasons = Object.fromEntries(health.refused.map((r) => [r.name, r.reason]));
  assert.match(reasons.tampered, /does not match the lock/);
  assert.match(reasons.missing, /missing bundle/);
  assert.equal((await call({ piece: 'tampered', action: 'echo' })).status, 404);
});

test('the verified bytes are what runs, even if the file changes later', async () => {
  const { bundles } = loadBundles({ lockPath, dir });
  writeFileSync(join(dir, 'test-1.0.0.cjs'), 'exports.x = 1');
  try {
    const result = await runInWorker(bundles.get('test'), { mode: 'run', action: 'echo', credential: KEY, props: { text: 'a' }, egress: [] });
    assert.equal(result.ok, true);
  } finally {
    writeFileSync(join(dir, 'test-1.0.0.cjs'), PIECE);
  }
});

// --- the API ---------------------------------------------------------------------------

test('callers need the token', async () => {
  assert.equal((await call({ action: 'echo' }, 'wrong-token-wrong-token')).status, 401);
  const res = await fetch(`${url}/v1/pieces`);
  assert.equal(res.status, 401);
  const pieces = await (await fetch(`${url}/v1/pieces`, { headers: { authorization: `Bearer ${TOKEN}` } })).json();
  assert.equal(pieces.pieces.test.sha256, sha(PIECE));
  assert.ok(pieces.pieces.test.actions.some((a) => a.name === 'echo'));
});

test('requests are checked before anything runs', async () => {
  assert.equal((await call({ action: 'nope' })).status, 404);
  assert.equal((await call({ piece: 'other', action: 'echo' })).status, 404);
  assert.equal((await call({ action: 'echo', egress: undefined })).status, 400);
  assert.equal((await call({ action: 'echo', props: [1] })).status, 400);
});

test('an action gets its auth, props with defaults, a store, and BEGIN', async () => {
  const echo = await call({ action: 'echo', props: { text: 'hi' } });
  assert.deepEqual(echo.body, { ok: true, output: { text: 'hi', mode: 'plain', key: 16 }, files: [] });
  const store = await call({ action: 'store' });
  assert.deepEqual(store.body.output, { got: 1, type: 'BEGIN' });
});

test('files come back to the caller, to be stored under the tenant prefix', async () => {
  const { body } = await call({ action: 'file' });
  assert.equal(body.output, 'agent-builder-file://0/a.txt');
  assert.deepEqual(body.files, [{ name: 'a.txt', data: Buffer.from('hi').toString('base64') }]);
});

test("a run's file arrives as the piece's file value; nothing else becomes one", async () => {
  const marked = { __agent_builder_file: true, filename: 'invoice.pdf', extension: 'pdf',
                   base64: Buffer.from('%PDF-1.7').toString('base64') };
  const lookalike = { filename: 'x', base64: 'aGk=' };  // no mark: just data
  const { body } = await call({ action: 'attach', props: { file: marked, other: lookalike } });
  assert.equal(body.ok, true, JSON.stringify(body));
  assert.deepEqual(body.output, { name: 'invoice.pdf', ext: 'pdf', isBuffer: true, text: '%PDF-1.7',
                                  base64: marked.base64, other: lookalike });
});

test('a credential of the wrong kind is refused', async () => {
  const { body } = await call({ action: 'echo', props: { text: 'x' }, credential: { type: 'oauth2', access_token: 't' } });
  assert.equal(body.error.code, 'not_authenticated');
});

// --- what pieces can't do --------------------------------------------------------------

test('unsupported context is refused, not faked', async () => {
  for (const action of ['server', 'flows']) {
    const { body } = await call({ action });
    assert.equal(body.ok, false);
    assert.match(body.error.message, new RegExp(`context.${action}`));
  }
  const pause = await call({ action: 'pause' });
  assert.match(pause.body.error.message, /workflow/);
});

test('the piece sees no environment', async () => {
  const { body } = await call({ action: 'env' });
  assert.deepEqual(body.output, []);
});

test('child processes are refused', async () => {
  const { body } = await call({ action: 'spawn' });
  assert.match(body.error.message, /may not use 'node:child_process'/);
  // A library may import it when it loads; using it is refused all the same.
  const loaded = await call({ action: 'spawnLoaded' });
  assert.equal(loaded.body.ok, false);
  assert.match(loaded.body.error.message, /may not use 'child_process'/);
});

test('the network is limited to the connector’s hosts, over https', async () => {
  const other = await call({ action: 'fetch', props: { url: 'https://evil.example/x' }, egress: ['api.example.com'] });
  assert.match(other.body.error.message, /evil\.example is not allowed/);
  const plain = await call({ action: 'fetch', props: { url: 'http://api.example.com/x' }, egress: ['api.example.com'] });
  assert.match(plain.body.error.message, /https only/);
  const metadata = await call({ action: 'http', egress: ['api.example.com'] });
  assert.match(metadata.body.error.message, /169\.254\.169\.254 is not allowed/);
  const wildcard = await call({ action: 'fetch', props: { url: 'https://example.com/x' }, egress: ['*.example.com'] });
  assert.match(wildcard.body.error.message, /example\.com is not allowed/); // *.x doesn't cover x
});

test('a piece cannot turn off TLS certificate checks', async (t) => {
  let cert, key;
  try {
    const d = mkdtempSync(join(tmpdir(), 'tls-'));
    execFileSync('openssl', ['req', '-x509', '-newkey', 'rsa:2048', '-nodes', '-keyout', join(d, 'k'), '-out', join(d, 'c'), '-days', '1', '-subj', '/CN=localhost'], { stdio: 'ignore' });
    [cert, key] = [readFileSync(join(d, 'c')), readFileSync(join(d, 'k'))];
  } catch {
    t.skip('needs openssl to make a self-signed certificate');
    return;
  }
  const server = https.createServer({ cert, key }, (_, res) => res.end('ok'));
  await new Promise((r) => server.listen(0, '127.0.0.1', r));
  try {
    const target = `https://localhost:${server.address().port}/`;
    // The piece sets NODE_TLS_REJECT_UNAUTHORIZED=0, as Activepieces' HTTP client does,
    // then calls a server with a self-signed certificate: the check still applies.
    const result = await runInWorker(runtime.bundles.get('test'), { mode: 'run', action: 'tls', credential: KEY, props: { url: target }, egress: ['localhost'] });
    assert.equal(result.ok, false);
    assert.match(result.error.message, /DEPTH_ZERO_SELF_SIGNED_CERT/);
  } finally {
    server.close();
  }
});

function selfSigned(t) {
  try {
    const d = mkdtempSync(join(tmpdir(), 'tls-'));
    execFileSync('openssl', ['req', '-x509', '-newkey', 'rsa:2048', '-nodes', '-keyout', join(d, 'k'), '-out', join(d, 'c'), '-days', '1', '-subj', '/CN=localhost', '-addext', 'subjectAltName=DNS:localhost'], { stdio: 'ignore' });
    return [readFileSync(join(d, 'c')), readFileSync(join(d, 'k'))];
  } catch {
    t.skip('needs openssl to make a self-signed certificate');
    return null;
  }
}

// A stand-in for the sandbox's egress proxy: it records each CONNECT, refuses hosts
// it doesn't allow (407, as Smokescreen does), and tunnels the rest to `target`.
async function fakeProxy(allow, target) {
  const seen = [];
  const server = net.createServer((client) => {
    client.once('data', (data) => {
      const line = data.toString('latin1').split('\r\n')[0];
      seen.push(line);
      const [method, hostPort] = line.split(' ');
      if (method !== 'CONNECT' || !allow.includes(hostPort)) {
        client.end('HTTP/1.1 407 Request Rejected by Proxy\r\nContent-Length: 0\r\n\r\n');
        return;
      }
      const upstream = net.connect(target, '127.0.0.1', () => {
        client.write('HTTP/1.1 200 Connection established\r\n\r\n');
        client.pipe(upstream).pipe(client);
      });
      upstream.on('error', () => client.destroy());
    });
    client.on('error', () => {});
  });
  await new Promise((r) => server.listen(0, '127.0.0.1', r));
  return { seen, server, proxy: { host: '127.0.0.1', port: server.address().port } };
}

test('in a sandbox, every TLS connection goes through the egress proxy', async (t) => {
  const pair = selfSigned(t);
  if (!pair) return;
  const [cert, key] = pair;
  const site = https.createServer({ cert, key }, (_, res) => res.end('through the tunnel'));
  await new Promise((r) => site.listen(0, '127.0.0.1', r));
  const { seen, server, proxy } = await fakeProxy(['localhost:443'], site.address().port);
  const run = (action, props, egress = ['localhost', 'refused.test']) =>
    runInWorker(runtime.bundles.get('test'), { mode: 'run', action, credential: KEY, props, egress, proxy });
  try {
    // A library's own agent (as axios with `proxy: false` uses) still goes through it,
    // with TLS end to end: the certificate is checked against the real host name.
    const own = await run('agentGet', { url: 'https://localhost/', ca: cert.toString() });
    assert.deepEqual([own.ok, own.output], [true, 'through the tunnel']);
    assert.deepEqual(seen, ['CONNECT localhost:443 HTTP/1.1']);
    const viaFetch = await run('fetch', { url: 'https://localhost/' });
    assert.equal(viaFetch.ok, false); // the self-signed certificate, checked through the tunnel
    assert.equal(seen.length, 2);
    // The proxy's refusal is the answer, even for a host the runtime would allow.
    const refused = await run('agentGet', { url: 'https://refused.test/' });
    assert.match(refused.error.message, /egress proxy refused refused\.test/);
    // Not port 443, or not TLS: refused before anything leaves.
    const port = await run('agentGet', { url: 'https://localhost:8443/' });
    assert.match(port.error.message, /port 443 only/);
    // A raw host that would write more than a host into the CONNECT line.
    const smuggled = await runInWorker(runtime.bundles.get('test'), {
      mode: 'run', action: 'tlsHost', credential: KEY, props: { host: 'x\r\nX: y\r\n\r\n.refused.test' }, egress: ['*.refused.test'], proxy,
    });
    assert.match(smuggled.error.message, /that host name/);
    const tcp = await run('rawTcp', {});
    assert.match(tcp.error.message, /over TLS only/);
    assert.equal(seen.length, 3);
  } finally {
    server.close();
    site.close();
  }
});

// --- failures -------------------------------------------------------------------------

test('provider errors are normalised without the request', async () => {
  const { body } = await call({ action: 'provider401' });
  assert.deepEqual(body.error, { code: 'not_authenticated', message: 'the provider returned 401: bad key', retryable: false, status: 401, sent: false });
});

test('actions run in UTC, whatever the host’s zone (#218)', async () => {
  const { body } = await call({ action: 'zone' });
  assert.deepEqual(body.output, { offset: 0, zone: 'UTC' });
});

test('a client that puts the status on the error itself is read too (#218)', async () => {
  // Notion's client: error.status and error.body, no error.response.
  const cases = { 404: ['invalid_input', false], 401: ['not_authenticated', false], 503: ['connector_error', true] };
  for (const [status, [code, retryable]] of Object.entries(cases)) {
    const { body } = await call({ action: 'ownStatus', props: { status: Number(status) } });
    assert.equal(body.ok, false);
    assert.equal(body.error.code, code, `status ${status}`);
    assert.equal(body.error.retryable, retryable, `status ${status}`);
    assert.match(body.error.message, new RegExp(`returned ${status}: Could not find page`));
  }
  // Not an HTTP status: left alone.
  const { body } = await call({ action: 'ownStatus', props: { status: 7 } });
  assert.equal(body.error.code, 'connector_error');
  assert.equal(body.error.retryable, false);
});

test('a 429 carries the provider’s Retry-After, and says the request was sent', async () => {
  const result = await runInWorker(runtime.bundles.get('test'), {
    mode: 'run',
    action: 'strict',
    credential: KEY,
    props: { url: 'https://api.example.com/x' },
    egress: [],
    network: [{ method: 'GET', url: 'https://api.example.com/x', status: 429, headers: { 'retry-after': '30' }, body: { message: 'slow down' } }],
  });
  assert.deepEqual(result.error, {
    code: 'rate_limited', message: 'the provider returned 429: slow down', retryable: true, status: 429, retry_after: 30, sent: true,
  });
  const refused = await runInWorker(runtime.bundles.get('test'), {
    mode: 'run', action: 'server', credential: KEY, props: {}, egress: [],
  });
  assert.equal(refused.error.sent, false); // nothing left the process
});

test('a library never retries a 429, or a write’s 5xx, inside the call', async () => {
  const run = (status, writes) =>
    runInWorker(runtime.bundles.get('test'), {
      mode: 'run', action: 'retry', credential: KEY, props: { url: 'https://api.example.com/send' }, egress: [], writes,
      network: [1, 2, 3].map(() => ({ method: 'POST', url: 'https://api.example.com/send', status, headers: { 'retry-after': '5' }, body: { message: 'busy' } })),
    });
  const limited = await run(429, false);
  assert.equal(limited.requests.length, 1);
  assert.deepEqual(limited.error, { code: 'rate_limited', message: 'the provider returned 429: busy', retryable: true, status: 429, retry_after: 5, sent: true });
  const failed = await run(502, true);
  assert.equal(failed.requests.length, 1);
  assert.equal(failed.error.code, 'connector_error');
  assert.equal(failed.error.status, 502);
  // GitHub's rate limit is a 403 with no requests left until the reset time.
  const reset = String(Math.floor(Date.now() / 1000) + 60);
  const github = await runInWorker(runtime.bundles.get('test'), {
    mode: 'run', action: 'retry', credential: KEY, props: { url: 'https://api.example.com/send' }, egress: [],
    network: [{ method: 'POST', url: 'https://api.example.com/send', status: 403, headers: { 'x-ratelimit-remaining': '0', 'x-ratelimit-reset': reset }, body: { message: 'API rate limit exceeded' } }],
  });
  assert.equal(github.error.code, 'rate_limited');
  assert.ok(github.error.retry_after > 50 && github.error.retry_after <= 60);
  // A read may let its library retry a 5xx.
  const read = await run(502, false);
  assert.equal(read.requests.length, 3);
});

test('a slow or spinning action is stopped at the timeout', async () => {
  for (const action of ['slow', 'spin']) {
    const started = Date.now();
    const { body } = await call({ action });
    assert.equal(body.error.code, 'execution_timed_out');
    assert.ok(Date.now() - started < 4000);
  }
});

test('beyond the concurrency limit, callers get a retryable 503', async () => {
  const running = [call({ action: 'slow' }), call({ action: 'slow' })];
  await new Promise((r) => setTimeout(r, 200));
  const third = await call({ action: 'echo', props: { text: 'x' } });
  assert.equal(third.status, 503);
  assert.equal(third.body.retryable, true);
  await Promise.all(running);
});

test('the credential never appears in what the runtime logs', async () => {
  const events = [];
  const r = await createRuntime({ token: TOKEN, lockPath, dir, log: (e) => events.push(e) });
  await new Promise((res) => r.server.listen(0, '127.0.0.1', res));
  const port = r.server.address().port;
  await fetch(`http://127.0.0.1:${port}/v1/run`, {
    method: 'POST',
    headers: { authorization: `Bearer ${TOKEN}` },
    body: JSON.stringify({ piece: 'test', action: 'echo', egress: [], credential: KEY, props: { text: 'private words' }, call: { tenant_id: 't1' } }),
  });
  r.server.close();
  const logged = JSON.stringify(events);
  assert.ok(logged.includes('"tenant_id":"t1"'));
  assert.ok(!logged.includes('secret-key-value') && !logged.includes('private words'));
});

test('a call\'s trace ID is on the runtime\'s log line, and a bad one is ignored', async () => {
  const { traceOf } = await import('../src/server.js');
  const trace = '4bf92f3577b34da6a3ce929d0e0e4736';
  assert.deepEqual(traceOf({ traceparent: `00-${trace}-00f067aa0ba902b7-01` }), {
    trace_id: trace,
    parent_span_id: '00f067aa0ba902b7',
  });
  for (const bad of ['', 'nonsense', `01-${trace}-00f067aa0ba902b7-01`, `00-${'0'.repeat(32)}-00f067aa0ba902b7-01`]) {
    assert.deepEqual(traceOf({ traceparent: bad }), {});
  }
  const events = [];
  const r = await createRuntime({ token: TOKEN, lockPath, dir, log: (e) => events.push(e) });
  await new Promise((res) => r.server.listen(0, '127.0.0.1', res));
  const port = r.server.address().port;
  await fetch(`http://127.0.0.1:${port}/v1/run`, {
    method: 'POST',
    headers: { authorization: `Bearer ${TOKEN}`, traceparent: `00-${trace}-00f067aa0ba902b7-01` },
    body: JSON.stringify({ piece: 'test', action: 'echo', egress: [], credential: KEY, props: { text: 'x' }, call: { tenant_id: 't1' } }),
  });
  r.server.close();
  const action = events.find((e) => e.event === 'action');
  assert.equal(action.trace_id, trace);
  assert.equal(action.parent_span_id, '00f067aa0ba902b7');
});
